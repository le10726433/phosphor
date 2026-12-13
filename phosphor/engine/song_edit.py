"""Insert and delete whole bars in a Composer song (stage IB; no Qt).

Items at or after the edit move by whole bars: beat-based data (clips, notes, audio clip starts,
markers, tempo changes, the loop) by beats, meter changes by bars, and the audio tracks' pan,
phase and effect lanes (song seconds) by the matching seconds. Items that cross an edit point are
split there, so the song sounds the same before the edit and, shifted, after it. Each function is
pure and returns a validated Project, or raises ValueError without building one.
"""
from dataclasses import replace

from phosphor.engine import audio_edit, beam_lanes
from phosphor.engine.audio_clips import MAX_AUDIO_CLIPS, TRACK_LANE_SECONDS
from phosphor.engine.automation import MAX_POINTS
from phosphor.engine.composition import (DEFAULT_CLIP_BEATS, MAX_BEATS, MAX_CLIPS, MAX_NOTES,
                                         validate_project)
from phosphor.engine.tempo_map import Meter, TempoMap


def _check_bar_count(bar, count):
    if type(bar) is not int or bar < 1:
        raise ValueError('The bar number must be a whole number of at least 1.')
    if type(count) is not int or not 1 <= count <= 64:
        raise ValueError('The number of bars must be a whole number from 1 to 64.')


def _bar_length(meter, bar):
    index = 0
    for i, start_bar in enumerate(meter.bars):
        if int(start_bar) <= bar: index = i
        else: break
    return float(meter.lengths[index])


def _tempo_before(project, beat):
    bpm = project.bpm
    for at, value in project.tempo_changes:
        if at < beat: bpm = value
        else: break
    return bpm


def insert_info(project, before_bar, count):
    _check_bar_count(before_bar, count)
    meter = Meter(project.meter_changes)
    b = before_bar - 1
    T = float(meter.bar_start(b))
    L = _bar_length(meter, b - 1 if b else 0)
    dB = float(count) * L
    dS = dB * 60. / _tempo_before(project, T)
    return T, dB, dS


def bar_range_info(project, first_bar, count):
    _check_bar_count(first_bar, count)
    meter = Meter(project.meter_changes)
    a = first_bar - 1
    A = float(meter.bar_start(a))
    B = float(meter.bar_start(a + count))
    return A, B - A, float(project.seconds(B)) - float(project.seconds(A))


def _split_scene(clip, beat):
    from phosphor.engine.lane_access import shift_clip_lanes
    elapsed = beat - clip.start
    left = replace(clip, length=elapsed)
    right = replace(shift_clip_lanes(clip, -elapsed), start=beat, length=clip.end - beat,
                    time_offset=clip.time_offset + elapsed if clip.local_time else clip.time_offset)
    return left, right


def _split_audio(project, clip, beat):
    local = float(project.seconds(beat)) - float(project.seconds(clip.start))
    points = clip.gain_points
    left = replace(clip, duration=local, fade_in=min(clip.fade_in, local), fade_out=0.,
                   gain_points=audio_edit.cut_points(points, 0., local))
    rest = clip.duration - local
    right = replace(clip, start=float(beat), offset=clip.offset + local, duration=rest, fade_in=0.,
                    fade_out=min(clip.fade_out, rest),
                    gain_points=audio_edit.shift_points(audio_edit.cut_points(points, local, None), -local))
    return left, right


def _retime_local_clip(clip, old_project, new_project, start, shift_seconds):
    """clip moved to `start`; a local-time clip whose time origin the move does not carry along
    exactly (a tempo change between its origin and the edit) gets a time offset that keeps its
    seconds clock continuous. Clip lanes are measured from the clip start and need nothing."""
    moved = replace(clip, start=start)
    if not clip.local_time or not (old_project.tempo_changes or new_project.tempo_changes):
        return moved
    origin_seconds = float(old_project.seconds(clip.start - clip.time_offset)) + shift_seconds
    offset = start - float(new_project.beats(origin_seconds))
    return moved if abs(offset - clip.time_offset) <= 1e-9 else replace(moved, time_offset=offset)


def _insert_lane(points, at, seconds):
    if not points: return points
    at, seconds = float(at), float(seconds)
    left = [p for p in points if p[0] < at]
    right = [p for p in points if p[0] >= at]
    if not left or not right:
        result = tuple((p[0] + seconds, *p[1:]) if p[0] >= at else p for p in points)
    else:
        left[-1], boundary = audio_edit._split_gain(points, len(left)-1, at)
        value = boundary[1]
        extra = ((at + seconds, *boundary[1:]),) if right[0][0] > at else ()
        result = (tuple(left) + ((at, value, 'hold'),) + extra
                  + tuple((p[0] + seconds, *p[1:]) for p in right))
    if len(result) > MAX_POINTS:
        raise ValueError(f'An automation lane would pass {MAX_POINTS} points.')
    return result


def _delete_lane(points, A_s, B_s):
    if not points: return points
    A_s, B_s = float(A_s), float(B_s)
    dS = B_s - A_s
    left = [p for p in points if p[0] < A_s]
    inside = [p for p in points if A_s <= p[0] < B_s]
    right = [p for p in points if p[0] >= B_s]
    if not inside and not right:
        return points
    if left:
        left[-1], boundary = audio_edit._split_gain(points, len(left)-1, A_s)
        vL = boundary[1]
    else:
        vL = points[0][1]
    boundary = audio_edit._boundary(points, B_s)
    result = []
    if left or inside:
        result.extend(left)
        result.append((A_s, vL, 'hold'))
        if not (right and right[0][0] == B_s):
            result.append((A_s, *boundary[1:]))
        while len(right) >= 2 and right[1][0] == B_s:
            right = right[1:]
    # t - dS can round below A_s (t == B_s): clamp, so times never decrease.
    result.extend((max(A_s, p[0] - dS), *p[1:]) for p in right)
    result = tuple(result)
    if len(result) > MAX_POINTS:
        raise ValueError(f'An automation lane would pass {MAX_POINTS} points.')
    return result


def _map_track_lanes(project, fn):
    tracks = []
    for track in project.audio_tracks:
        effects = tuple(replace(effect, lanes=tuple((name, fn(points)) for name, points in effect.lanes))
                        for effect in track.effects)
        tracks.append(replace(track, pan_points=fn(track.pan_points), phase_points=fn(track.phase_points),
                              effects=effects))
    return replace(project, audio_tracks=tuple(tracks))


def _edit_beam(beam, at, end, insert=False):
    result = []
    for name, lane in beam:
        points = lane.points
        if name in beam_lanes.SCALAR_LANES:
            points = _insert_lane(points, at, end) if insert else _delete_lane(points, at, end)
        elif points:
            if insert:
                points = tuple((p[0] + end, *p[1:]) if p[0] >= at else p for p in points)
            else:
                # Colour cuts retain the evaluated stop; interpolation handles are blend fractions.
                color = beam_lanes.color_value(replace(lane, function=None), end, 0., points[0][1])
                tail = [p for p in points if p[0] >= end]
                shape = next((p[2:] for p in reversed(points) if p[0] <= end), ('linear',))
                cut = () if tail and tail[0][0] == end else ((at, color, *shape),)
                points = (tuple(p for p in points if p[0] < at) + cut
                          + tuple((max(at, p[0] - (end-at)), *p[1:]) for p in tail))
        result.append((name, replace(lane, points=points)))
    return tuple(result)


def insert_bars(project, before_bar, count):
    T, dB, dS = insert_info(project, before_bar, count)
    if T > MAX_BEATS:
        raise ValueError(f'Bar {before_bar} is past the end of the timeline.')
    if float(project.end_beats) + dB > MAX_BEATS:
        raise ValueError(f'Inserting {count} bars would pass the {MAX_BEATS:g}-beat limit.')

    b = before_bar - 1
    new_tempo = tuple((beat + dB if beat >= T else beat, bpm) for beat, bpm in project.tempo_changes)
    if len(new_tempo) > 256:
        raise ValueError('Inserting bars would pass the 256-change limit.')
    for beat, _ in new_tempo:
        if beat > MAX_BEATS:
            raise ValueError(f'Inserting {count} bars would pass the {MAX_BEATS:g}-beat limit.')

    # Changes at or after the point move with the bars. At bar 1 a change at bar 0 stays: it is
    # bar 1's meter, which the new bars copy.
    new_meter = tuple((bar + count, n, d) if bar >= b and not (b == 0 and bar == 0) else (bar, n, d)
                      for bar, n, d in project.meter_changes)
    if len(new_meter) > 256:
        raise ValueError('Inserting bars would pass the 256-change limit.')
    TempoMap(project.bpm, new_tempo)
    Meter(new_meter)
    new_base = replace(project, tempo_changes=new_tempo, meter_changes=new_meter)
    T_s = float(project.seconds(T))

    clips = []
    for clip in project.clips:
        pieces = _split_scene(clip, T) if clip.start < T < clip.end else (clip,)
        for piece in pieces:
            if piece.start >= T:
                clips.append(_retime_local_clip(piece, project, new_base, piece.start + dB, dS))
            else:
                clips.append(piece)
    if len(clips) > MAX_CLIPS:
        raise ValueError(f'Inserting {count} bars would pass the {MAX_CLIPS}-clip limit.')
    for clip in clips:
        if abs(float(clip.time_offset)) > MAX_BEATS:
            raise ValueError('Inserting bars would push a clip time offset past the beat limit.')

    notes = []
    for note in project.notes:
        if note.start >= T:
            notes.append(replace(note, start=note.start + dB))
        elif note.start < T < note.end:
            left_length = T - note.start
            notes.append(replace(note, length=left_length, glide=min(note.glide, left_length)))
            notes.append(replace(note, start=T + dB, length=note.end - T, glide=0.))
        else:
            notes.append(note)
    notes = tuple(sorted(notes, key=lambda note: note.start))
    if len(notes) > MAX_NOTES:
        raise ValueError(f'Inserting {count} bars would pass the {MAX_NOTES}-note limit.')

    audio = []
    for clip in project.audio_clips:
        s0 = float(project.seconds(clip.start))
        s1 = s0 + clip.duration
        if s0 < T_s - 1e-9 and s1 > T_s + 1e-9:
            audio.extend(_split_audio(project, clip, T))
        else:
            audio.append(clip)
    # Classified in seconds with the split's tolerance: a clip starting a hair before the point
    # (beats(seconds(x)) rounding) is not split and must move, not stay in the gap.
    audio = [replace(clip, start=clip.start + dB) if float(project.seconds(clip.start)) >= T_s - 1e-9 else clip
             for clip in audio]
    audio.sort(key=lambda clip: (clip.start, clip.track))
    if len(audio) > MAX_AUDIO_CLIPS:
        raise ValueError(f'Inserting {count} bars would pass the {MAX_AUDIO_CLIPS}-audio-clip limit.')
    audio = tuple(audio)

    markers = tuple((beat + dB if beat >= T else beat, name) for beat, name in project.markers)
    for beat, _ in markers:
        if beat > MAX_BEATS:
            raise ValueError(f'Inserting {count} bars would pass the {MAX_BEATS:g}-beat limit.')

    loop_start = project.loop_start + dB if project.loop_start >= T else project.loop_start
    loop_end = project.loop_end + dB if project.loop_end > T else project.loop_end
    if loop_end > MAX_BEATS:
        raise ValueError(f'Inserting {count} bars would pass the {MAX_BEATS:g}-beat limit.')

    tracks = _map_track_lanes(new_base, lambda points: _insert_lane(points, T_s, dS)).audio_tracks
    for track in tracks:
        lanes = [track.pan_points, track.phase_points]
        lanes.extend(points for effect in track.effects for _, points in effect.lanes)
        for points in lanes:
            if points and points[-1][0] > TRACK_LANE_SECONDS:
                raise ValueError(f'Inserting {count} bars would pass the {TRACK_LANE_SECONDS:g}-second track lane limit.')

    return validate_project(replace(project, notes=notes, clips=tuple(clips), loop_start=loop_start,
                                    loop_end=loop_end, markers=markers, tempo_changes=new_tempo,
                                    meter_changes=new_meter, audio_clips=audio, audio_tracks=tracks,
                                    beam=_edit_beam(project.beam, T, dB, insert=True)))


def delete_bars(project, first_bar, count):
    """Delete bars first_bar..first_bar+count-1 and close the gap."""
    A, dB, dS = bar_range_info(project, first_bar, count)
    B = A + dB
    if A >= MAX_BEATS:
        raise ValueError(f'Bar {first_bar} is past the end of the timeline.')
    A_s = float(project.seconds(A))
    B_s = float(project.seconds(B))

    a = first_bar - 1
    new_bpm = project.bpm
    new_tempo = [change for change in project.tempo_changes if change[0] < A]
    at_b = [(A, bpm) for beat, bpm in project.tempo_changes if beat == B]
    after = [(beat - dB, bpm) for beat, bpm in project.tempo_changes if beat > B]
    if at_b:
        if A == 0:
            new_bpm = at_b[0][1]
        else:
            new_tempo.extend(at_b)
    else:
        vB = project.bpm
        for beat, bpm in project.tempo_changes:
            if beat <= B: vB = bpm
            else: break
        if vB != _tempo_before(project, A):
            if A == 0:
                new_bpm = vB
            else:
                new_tempo.append((A, vB))
    new_tempo.extend(after)
    new_tempo = tuple(new_tempo)

    new_meter = [change for change in project.meter_changes if change[0] < a]
    tail = [(bar - count, n, d) for bar, n, d in project.meter_changes if bar >= a + count]
    if not any(bar == a + count for bar, _, _ in project.meter_changes):
        inside = [change for change in project.meter_changes if a <= change[0] < a + count]
        if inside:
            new_meter.append((a, inside[-1][1], inside[-1][2]))
    new_meter.extend(tail)
    new_meter = tuple(new_meter)
    TempoMap(new_bpm, new_tempo)
    Meter(new_meter)
    new_base = replace(project, bpm=new_bpm, tempo_changes=new_tempo, meter_changes=new_meter)

    clips = []
    for clip in project.clips:
        pieces = _split_scene(clip, A) if clip.start < A < clip.end else (clip,)
        split = []
        for piece in pieces:
            if piece.start < B < piece.end:
                split.extend(_split_scene(piece, B))
            else:
                split.append(piece)
        for piece in split:
            if piece.start >= B:
                clips.append(_retime_local_clip(piece, project, new_base, piece.start - dB, -dS))
            elif piece.start >= A:
                continue
            else:
                clips.append(piece)
    if not clips:
        raise ValueError('Composer always keeps one scene clip: delete fewer bars.')
    if len(clips) > MAX_CLIPS:
        raise ValueError(f'Deleting {count} bars would pass the {MAX_CLIPS}-clip limit.')
    for clip in clips:
        if abs(float(clip.time_offset)) > MAX_BEATS:
            raise ValueError('Deleting bars would push a clip time offset past the beat limit.')

    notes = []
    for note in project.notes:
        if note.start >= B:
            notes.append(replace(note, start=note.start - dB))
        elif note.end <= A:
            notes.append(note)
        elif note.start >= A and note.end <= B:
            continue
        else:
            if note.start < A:
                left_length = A - note.start
                notes.append(replace(note, length=left_length, glide=min(note.glide, left_length)))
            if note.end > B:
                notes.append(replace(note, start=A, length=note.end - B, glide=0.))
    notes = tuple(sorted(notes, key=lambda note: note.start))
    if len(notes) > MAX_NOTES:
        raise ValueError(f'Deleting {count} bars would pass the {MAX_NOTES}-note limit.')

    audio = []
    for clip in project.audio_clips:
        s0 = float(project.seconds(clip.start))
        s1 = s0 + clip.duration
        pieces = (_split_audio(project, clip, A)
                  if s0 < A_s - 1e-9 and s1 > A_s + 1e-9 else (clip,))
        for piece in pieces:
            p0 = float(project.seconds(piece.start))
            p1 = p0 + piece.duration
            if p0 < B_s - 1e-9 and p1 > B_s + 1e-9:
                audio.extend(_split_audio(project, piece, B))
            else:
                audio.append(piece)
    result_audio = []
    for clip in audio:  # In seconds, with the split's tolerance (see insert_bars).
        s0 = float(project.seconds(clip.start))
        if s0 >= B_s - 1e-9:
            result_audio.append(replace(clip, start=max(0., clip.start - dB)))
        elif s0 < A_s - 1e-9:
            result_audio.append(clip)
    result_audio.sort(key=lambda clip: (clip.start, clip.track))
    if len(result_audio) > MAX_AUDIO_CLIPS:
        raise ValueError(f'Deleting {count} bars would pass the {MAX_AUDIO_CLIPS}-audio-clip limit.')
    audio = tuple(result_audio)

    markers = tuple((beat, name) for beat, name in project.markers if beat < A)
    markers += tuple((beat - dB, name) for beat, name in project.markers if beat >= B)

    def map_beat(beat):
        if beat <= A: return beat
        if beat < B: return A
        return beat - dB
    loop_start = map_beat(project.loop_start)
    loop_end = map_beat(project.loop_end)
    loop = project.loop
    if loop_end <= loop_start:
        loop, loop_start, loop_end = False, 0., DEFAULT_CLIP_BEATS

    tracks = _map_track_lanes(new_base, lambda points: _delete_lane(points, A_s, B_s)).audio_tracks

    return validate_project(replace(project, bpm=new_bpm, notes=notes, clips=tuple(clips),
                                    loop=loop, loop_start=loop_start, loop_end=loop_end,
                                    markers=markers, tempo_changes=new_tempo,
                                    meter_changes=new_meter, audio_clips=audio,
                                    audio_tracks=tracks, beam=_edit_beam(project.beam, A, B)))
