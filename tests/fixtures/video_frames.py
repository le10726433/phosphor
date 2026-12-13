"""Deterministic synthetic grayscale frames for the video-trace geometry tests."""
import numpy as np


def moving_shapes(count=31, width=96, height=64):
    """White disc moving in x and white square moving in y on a black background."""
    rows, columns = np.ogrid[:height, :width]
    frames = []
    for index in range(count):
        amount = index/(count-1) if count > 1 else 0.
        disc_x, disc_y = 25. + 20.*amount, 24.
        square_x, square_y = 72., 40. - 10.*amount
        frame = np.zeros((height, width), dtype=np.uint8)
        disc = (columns-disc_x)**2 + (rows-disc_y)**2 <= 12.**2
        square = ((columns >= square_x-8.) & (columns < square_x+8.)
                  & (rows >= square_y-8.) & (rows < square_y+8.))
        frame[disc | square] = 255
        frames.append(frame)
    return frames


def ring(width=64, height=64):
    """One frame with a white annulus (outer 20, inner 10) centred in the image."""
    rows, columns = np.ogrid[:height, :width]
    distance = np.hypot(columns-(width-1)/2., rows-(height-1)/2.)
    frame = np.zeros((height, width), dtype=np.uint8)
    frame[(distance <= 20.) & (distance >= 10.)] = 255
    return frame


def with_line(frame):
    """Copy of a frame with a mid-gray one-pixel line across its middle row."""
    result = np.array(frame, copy=True)
    row = result.shape[0]//2
    lit = result[row] > 0
    result[row, lit] = 128
    return result
