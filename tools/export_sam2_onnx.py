"""Export the official SAM 2.1 tiny Transformers checkpoint for phosphor.

Tooling only: run in an isolated environment with torch, transformers, onnx,
onnxruntime and numpy. Nothing is downloaded (local_files_only=True), and no
phosphor module is imported. From oscilloscope_music, for example::

    python tools/export_sam2_onnx.py --weights-dir weights --out out/select-int8 --part select --size 1024 --weights int8 --check
    python tools/export_sam2_onnx.py --weights-dir weights --out out/track-fp16 --part track --size 512 --weights fp16 --check

Use --weights fp32 for the reference at either size. Uses the TorchScript ONNX
exporter (dynamo=False), opset 17, static image/memory sizes, dynamic point count.
The native low-resolution mask is S/4 (256 at 1024, 128 at 512). All floating
graph boundaries are float32, labels int32, and binarize is a float32 scalar.
Weights use symmetric per-output-channel int8 DQ, or fp16 compute/weights with
float32 boundaries. Biases, norms, embeddings and small tensors are not int8.

--check prints independent graph errors, thresholded mask IoUs, dynamic prompt
cases, occlusion/binarization cases and a 12-frame video comparison. Select has
no temporal graphs: its video check exports fp32 temporal auxiliaries in
OUT/_check_fp32, outside the shipping part. Both video loops get the same
source frames and frame-zero binary mask. The phosphor loop uses
fixed padded memories and a box/point-derived initial pointer; the untouched
Transformers video API uses variable memory, a mask-derived pointer and bf16
memory storage. Their video IoU is a behavioral comparison, not graph parity.
The reference is a separately loaded, unmodified 1024px model. At 512px only
video behavior is compared with that reference; reduced precision graphs are
also compared with same-size fp32 ONNX graphs. Checks fail on non-finite values,
1024px fp32 feature error > 1e-3 or mask IoU < .99, reduced precision mask IoU
< .97, or video mean IoU < .95 (including the decoded frame-zero mask).

The source checkpoint revision is pinned below; provenance records its actual
SHA-256 and package versions, sanitized arguments and this script's SHA-256.
Bitwise reproducibility requires the same packages, CPU and thread count.
"""

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform


MODEL_REPO = 'facebook/sam2.1-hiera-tiny'
REVISION = 'de431c4043854a71d8101e17995dfe596bf101a5'
SEED = 20261130
IO = {
    'vision_encoder': (['pixel_values'], ['feats0', 'feats1', 'feats2', 'feats2_no_mem', 'vision_pos_embed']),
    'mask_decoder': (['feats0', 'feats1', 'feats2_cond', 'input_points', 'input_labels'],
                     ['low_res_mask', 'high_res_mask', 'iou', 'object_score_logits', 'object_pointer']),
    'memory_encoder': (['feats2', 'high_res_mask', 'object_score_logits', 'binarize'],
                       ['memory_tokens', 'memory_pos']),
    'memory_attention': (['current_vision_features', 'current_vision_position_embeddings', 'memory', 'memory_pos'],
                         ['conditioned_feats']),
    'pointer_tpos': (['normalized_diffs'], ['pointer_pos']),
}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(2**20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def wrappers(model, size):
    """Small explicit adapters; decoder math adapted from Meta/HF (Apache 2.0)."""
    import torch
    from torch import nn
    from torch.nn import functional as F
    from types import MethodType

    grid = size // 16
    model.image_size = model.config.image_size = size
    model.backbone_feature_sizes = [[size // d, size // d] for d in (4, 8, 16)]
    model.config.vision_config.backbone_feature_sizes = model.backbone_feature_sizes
    model.prompt_encoder.input_image_size = size
    model.prompt_encoder.image_embedding_size = (grid, grid)
    model.prompt_encoder.mask_input_size = (4 * grid, 4 * grid)
    model.config.prompt_encoder_config.image_size = size
    model.config.memory_attention_rope_feat_sizes = [grid, grid]
    ma = model.memory_attention
    ma.position_ids = ma.precompute_positions(model.config)
    # Hiera interpolates its learned background embedding at the requested
    # patch grid and tiles its window embedding. Bake that input-independent
    # operation in float32, rather than resizing rounded fp16 parameters.
    for layer in model.vision_encoder.modules():
        if hasattr(layer, '_get_pos_embed'):
            layer.register_buffer('export_position', layer._get_pos_embed((size // 4, size // 4)).detach().clone())
            def fixed_position(self, hw):
                return self.export_position
            layer._get_pos_embed = MethodType(fixed_position, layer)

    class Vision(nn.Module):
        def __init__(self):
            super().__init__()
            self.encoder = model.vision_encoder
            self.conv0 = model.mask_decoder.conv_s0
            self.conv1 = model.mask_decoder.conv_s1
            self.no_memory = model.no_memory_embedding
            # These tables must be calculated before any fp16 conversion.
            sample = self.encoder(torch.zeros(1, 3, size, size), return_dict=True)
            self.register_buffer('pos', sample.fpn_position_encoding[-1].detach().clone())

        def forward(self, pixel_values):
            maps = self.encoder(pixel_values, return_dict=True).fpn_hidden_states
            raw = maps[-1]
            return (self.conv0(maps[0]), self.conv1(maps[1]), raw,
                    raw + self.no_memory.reshape(1, 256, 1, 1), self.pos)

    class Stability(nn.Module):
        def forward(self, single):
            # Keep this entire named scope in fp32 during ONNX conversion.
            # 256**2 positive pixels overflow when int64 counts cast to fp16.
            flat = single.flatten(-2)
            delta = model.mask_decoder.dynamic_multimask_stability_delta
            area_i = (flat > delta).sum(-1).float()
            area_u = (flat > -delta).sum(-1).float()
            score = torch.where(area_u > 0, area_i / area_u, 1.)
            return score >= model.mask_decoder.dynamic_multimask_stability_thresh

    class Decoder(nn.Module):
        def __init__(self):
            super().__init__()
            self.prompt = model.prompt_encoder
            self.decoder = model.mask_decoder
            self.pointer = model.object_pointer_proj
            self.no_object = model.no_object_pointer
            self.stability = Stability()
            self.register_buffer('image_pos', model.get_image_wide_positional_embeddings().detach().clone())

        def forward(self, feats0, feats1, feats2_cond, input_points, input_labels):
            d = self.decoder
            sparse, dense = self.prompt(input_points, input_labels.long(), None, None)
            tokens = torch.cat([d.obj_score_token.weight, d.iou_token.weight, d.mask_tokens.weight])
            tokens = torch.cat([tokens[None, None], sparse], dim=2)
            point, image = d.transformer(point_embeddings=tokens, image_embeddings=feats2_cond + dense,
                                         image_positional_embeddings=self.image_pos, attention_similarity=None)
            mask_tokens = point[:, :, 2:6]
            image = image.transpose(2, 3).reshape(1, 256, grid, grid)
            up = d.activation(d.upscale_layer_norm(d.upscale_conv1(image) + feats1))
            up = d.activation(d.upscale_conv2(up) + feats0)
            hyper = torch.stack([mlp(mask_tokens[:, :, i])
                                 for i, mlp in enumerate(d.output_hypernetworks_mlps)], dim=2)
            masks = (hyper @ up.reshape(1, 1, 32, -1)).reshape(1, 1, 4, 4 * grid, 4 * grid)
            ious = d.iou_prediction_head(point[:, :, 1])
            score = d.pred_obj_score_head(point[:, :, 0])
            best = ious[:, :, 1:].argmax(-1, keepdim=True) + 1
            best_mask = torch.gather(masks, 2, best[..., None, None].expand(1, 1, 1, 4 * grid, 4 * grid))
            best_iou = torch.gather(ious, 2, best)
            # Stability fallback changes masks/IoU, but keeps token zero for the
            # single-mask pointer, exactly as Sam2VideoMaskDecoder.forward does.
            stable = self.stability(masks[:, :, :1])
            single = torch.where(stable[..., None, None], masks[:, :, :1], best_mask)
            single_iou = torch.where(stable, ious[:, :, :1], best_iou)
            multi = ((input_labels != -1).sum(-1, keepdim=True) <= 1)
            low = torch.where(multi[..., None, None], best_mask, single).reshape(1, 1, 4 * grid, 4 * grid)
            iou = torch.where(multi, best_iou, single_iou).reshape(1, 1)
            token_idx = torch.where(multi, best, torch.zeros_like(best))
            token = torch.gather(mask_tokens, 2, token_idx[..., None].expand(1, 1, 1, 256))[:, :, 0]
            appearing = score > 0
            low = torch.where(appearing.reshape(1, 1, 1, 1), low, -1024.)
            high = F.interpolate(low, size=(size, size), mode='bilinear', align_corners=False)
            pointer = torch.where(appearing, self.pointer(token), self.no_object[None])
            return low, high, iou, score, pointer

    class Memory(nn.Module):
        def __init__(self):
            super().__init__()
            self.encoder = model.memory_encoder
            self.occluded = model.occlusion_spatial_embedding_parameter
            pe = self.encoder.position_encoding((1, 64, grid, grid), 'cpu', torch.float32)
            self.register_buffer('pos', pe.flatten(2).permute(2, 0, 1).clone())

        def forward(self, feats2, high_res_mask, object_score_logits, binarize):
            mask = torch.where(binarize > 0, (high_res_mask > 0).float(), high_res_mask.sigmoid())
            mask = mask * model.config.sigmoid_scale_for_mem_enc + model.config.sigmoid_bias_for_mem_enc
            encoded, _ = self.encoder(feats2, mask)
            encoded = encoded + (object_score_logits <= 0).float()[..., None, None] * self.occluded[..., None, None]
            # Deliberately no HF storage-only bfloat16 round-trip: ONNX pack
            # memories are float32 at the API boundary.
            return encoded.flatten(2).permute(2, 0, 1), self.pos

    class Attention(nn.Module):
        def __init__(self):
            super().__init__()
            self.layers = ma.layers
            self.norm = ma.layer_norm
            cos, sin = ma.rotary_emb(torch.zeros(1), ma.position_ids)
            self.register_buffer('cos', cos.clone())
            self.register_buffer('sin', sin.clone())

        def forward(self, current_vision_features, current_vision_position_embeddings, memory, memory_pos):
            x = (current_vision_features + .1 * current_vision_position_embeddings).transpose(0, 1).unsqueeze(1)
            for layer in self.layers:
                x = layer(x, memory.transpose(0, 1).unsqueeze(1), memory_pos.transpose(0, 1).unsqueeze(1),
                          (self.cos, self.sin), num_k_exclude_rope=64)
            return self.norm(x).reshape(1, grid * grid, 256).transpose(1, 2).reshape(1, 256, grid, grid)

    class Pointer(nn.Module):
        def __init__(self):
            super().__init__()
            self.proj = model.temporal_positional_encoding_projection_layer
            dims = torch.arange(128, dtype=torch.float32)
            self.register_buffer('divisor', 10000 ** (2 * torch.div(dims, 2, rounding_mode='floor') / 128))

        def forward(self, normalized_diffs):
            x = normalized_diffs[:, None] / self.divisor
            return self.proj(torch.cat([x.sin(), x.cos()], dim=-1))

    return {name: cls().eval() for name, cls in zip(IO, (Vision, Decoder, Memory, Attention, Pointer))}


def quantize_weights(graph):
    """Quantize only constant Conv/Gemm/MatMul operands, per output channel.

    Shared initializers are retained for non-weight uses. Identity aliases are
    resolved first (TorchScript deduplicates repeated weights this way).
    """
    import numpy as np
    import onnx
    from onnx import numpy_helper as nh, helper

    initial = {x.name: x for x in graph.graph.initializer}
    for node in graph.graph.node:
        if node.op_type == 'Identity' and node.input[0] in initial:
            initial[node.output[0]] = initial[node.input[0]]
    nodes, added, cache = [], [], {}
    for node in graph.graph.node:
        if node.op_type in ('Conv', 'MatMul', 'Gemm') and len(node.input) > 1 and node.input[1] in initial:
            name = node.input[1]
            array = nh.to_array(initial[name])
            attrs = {a.name: helper.get_attribute_value(a) for a in node.attribute}
            axis = 0 if node.op_type == 'Conv' or (node.op_type == 'Gemm' and attrs.get('transB', 0)) else array.ndim - 1
            if array.dtype == np.float32 and array.ndim >= 2 and array.size >= 1024:
                key = (name, axis)
                if key not in cache:
                    prefix = name + '_w8_axis' + str(axis)
                    scale = np.max(np.abs(array), axis=tuple(i for i in range(array.ndim) if i != axis)) / 127.
                    scale = np.maximum(scale, np.finfo(np.float32).tiny).astype(np.float32)
                    shape = [1] * array.ndim
                    shape[axis] = -1
                    quant = np.clip(np.rint(array / scale.reshape(shape)), -127, 127).astype(np.int8)
                    added.extend([nh.from_array(quant, prefix + '_q'), nh.from_array(scale, prefix + '_scale'),
                                  nh.from_array(np.zeros(scale.shape, np.int8), prefix + '_zero')])
                    nodes.append(helper.make_node('DequantizeLinear',
                                 [prefix + '_q', prefix + '_scale', prefix + '_zero'], [prefix],
                                 name=prefix + '_dq', axis=axis))
                    cache[key] = prefix
                node.input[1] = cache[key]
        nodes.append(node)
    # Dead-code elimination also removes fp32 copies and now-unused aliases.
    needed = {o.name for o in graph.graph.output}
    live = []
    for node in reversed(nodes):
        if any(o in needed for o in node.output):
            live.append(node)
            needed.update(node.input)
    originals = list(graph.graph.initializer)
    del graph.graph.node[:]
    graph.graph.node.extend(reversed(live))
    del graph.graph.initializer[:]
    graph.graph.initializer.extend(x for x in originals + added if x.name in needed)
    print('  int8 weight tensors:', len(cache), flush=True)
    onnx.checker.check_model(graph)
    return graph


def export_graph(module, inputs, name, path, precision, opset):
    import torch
    import onnx

    input_names, output_names = IO[name]
    dynamic = {key: {2: 'num_points'} for key in ('input_points', 'input_labels')} if name == 'mask_decoder' else None
    torch.onnx.export(module, inputs, str(path), input_names=input_names, output_names=output_names,
                      opset_version=opset, dynamo=False, external_data=False, dynamic_axes=dynamic,
                      do_constant_folding=True)
    graph = onnx.load(str(path))
    if precision == 'int8':
        graph = quantize_weights(graph)
    elif precision == 'fp16':
        from copy import deepcopy
        from onnxruntime.transformers.float16 import convert_float_to_float16
        graph = onnx.shape_inference.infer_shapes(graph)
        original_scope = [deepcopy(n) for n in graph.graph.node if n.name.startswith('/stability/')]
        scope_outputs = {o for n in original_scope for o in n.output}
        original_types = {v.name: deepcopy(v) for v in graph.graph.value_info}
        stability_nodes = [node.name for node in graph.graph.node if node.name.startswith('/stability/')]
        if name == 'mask_decoder' and not stability_nodes:
            raise AssertionError('Missing fp32 stability scope')
        graph = convert_float_to_float16(graph, keep_io_types=True, node_block_list=stability_nodes)
        if original_scope:
            # This ORT converter inserts fp32 -> fp16 -> fp32 pairs even
            # BETWEEN blocked nodes. Restore the complete fp32 island, so
            # pixel counts never pass through fp16, including on disk.
            cast_names = {o + suffix for o in scope_outputs
                          for suffix in ('_cast_to_fp16_node', '_cast_to_fp32_node')}
            kept = [n for n in graph.graph.node if n.name not in set(stability_nodes) | cast_names]
            for node in original_scope:
                for i, value in enumerate(node.input):
                    if value not in scope_outputs and value in original_types and original_types[value].type.tensor_type.elem_type == onnx.TensorProto.FLOAT:
                        node.input[i] = value + '_cast_to_fp32'
            kept.extend(original_scope)
            del graph.graph.node[:]
            graph.graph.node.extend(kept)
            generated = {o + suffix for o in scope_outputs for suffix in ('_cast_to_fp16', '_cast_to_fp32')}
            values = [v for v in graph.graph.value_info if v.name not in scope_outputs | generated]
            values.extend(original_types[o] for o in scope_outputs if o in original_types)
            del graph.graph.value_info[:]
            graph.graph.value_info.extend(values)
        # The converter also emits identical casts once per blocked consumer.
        unique, outputs = [], {}
        for node in graph.graph.node:
            key = tuple(node.output)
            if key in outputs:
                if node.op_type != 'Cast' or node.SerializeToString() != outputs[key].SerializeToString():
                    raise ValueError('fp16 conversion produced conflicting outputs')
                continue
            outputs[key] = node
            unique.append(node)
        del graph.graph.node[:]
        graph.graph.node.extend(unique)
        # ORT's converter appends boundary casts; serialize a valid topological
        # order as well as accepting what ORT itself can reorder on load.
        ready = {x.name for x in graph.graph.input} | {x.name for x in graph.graph.initializer} | {''}
        pending, ordered = list(graph.graph.node), []
        while pending:
            deferred = []
            for node in pending:
                if all(x in ready for x in node.input):
                    ordered.append(node)
                    ready.update(node.output)
                else:
                    deferred.append(node)
            if len(deferred) == len(pending):
                raise ValueError('fp16 conversion produced an unresolved dependency')
            pending = deferred
        del graph.graph.node[:]
        graph.graph.node.extend(ordered)
    # Exporter shape inference sometimes leaves symbolic output dimensions even
    # though only N is dynamic. Pin the boundary to the measured wrapper shapes.
    result = module(*inputs)
    if not isinstance(result, tuple):
        result = (result,)
    for value, tensor in zip(graph.graph.output, result):
        for dim, length in zip(value.type.tensor_type.shape.dim, tensor.shape):
            dim.ClearField('dim_param')
            dim.dim_value = int(length)
    initializers = sorted(graph.graph.initializer, key=lambda x: x.name)
    del graph.graph.initializer[:]
    graph.graph.initializer.extend(initializers)
    graph.producer_name = 'phosphor SAM2 official checkpoint exporter (TorchScript)'
    graph.doc_string = MODEL_REPO + '@' + REVISION
    onnx.checker.check_model(graph, full_check=True)
    onnx.save_model(graph, str(path), save_as_external_data=False)
    print(f'  {path.parent.name}/{path.name}: {path.stat().st_size / 2**20:.3f} MiB', flush=True)


def synthetic_clip(size):
    """Seeded textured disc, moving over an independently textured background."""
    import numpy as np

    rng = np.random.default_rng(SEED)
    y, x = np.mgrid[:size, :size].astype(np.float32) / size
    noise = rng.normal(0, 3, (size, size, 3))
    base = np.stack([45 + 14 * np.sin(25 * x), 65 + 10 * np.cos(22 * y), 75 + 9 * np.sin(17 * (x + y))], -1) + noise
    frames, masks = [], []
    for t in range(12):
        dx, dy = x - (.32 + .018 * t), y - (.45 + .004 * t)
        mask = dx * dx + dy * dy < .145**2
        texture = 12 * np.sin(dx * 170) * np.cos(dy * 140)
        disc = np.stack([210 + texture, 165 + texture, 80 + texture], -1) + noise
        frames.append(np.clip(np.where(mask[..., None], disc, base), 0, 255).astype(np.uint8))
        masks.append(mask)
    return frames, masks


def example_inputs(modules, pixels, size):
    import torch

    f = modules['vision_encoder'](pixels)
    pts = torch.tensor([[[[.32 * size, .45 * size]]]], dtype=torch.float32)
    labs = torch.ones(1, 1, 1, dtype=torch.int32)
    decode = (f[0], f[1], f[3], pts, labs)
    o = modules['mask_decoder'](*decode)
    memory = (f[2], o[1], o[3].reshape(1, 1), torch.tensor(0.))
    tokens, pos = modules['memory_encoder'](*memory)
    ptr = o[4].reshape(4, 1, 64).repeat(16, 1, 1)
    diffs = torch.linspace(0, 1, 16)
    ppos = modules['pointer_tpos'](diffs).repeat_interleave(4, 0).unsqueeze(1)
    attend = (f[2].flatten(2).permute(2, 0, 1).contiguous(), f[4].flatten(2).permute(2, 0, 1).contiguous(),
              torch.cat([tokens.repeat(7, 1, 1), ptr]), torch.cat([pos.repeat(7, 1, 1), ppos]))
    return {'vision_encoder': (pixels,), 'mask_decoder': decode, 'memory_encoder': memory,
            'memory_attention': attend, 'pointer_tpos': (diffs,)}


def session(path, threads):
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry('session.intra_op.allow_spinning', '0')
    opts.log_severity_level = 3
    return ort.InferenceSession(str(path), opts, providers=['CPUExecutionProvider'])


def mask_iou(a, b):
    import numpy as np

    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 1.


def stability_check(fp32_path, fp16_path, inputs, threads, size, reference, vision, processor):
    """Inspect the actual exported decision, including an overflowing full box."""
    import numpy as np
    import onnx
    from onnx import helper, TensorProto
    import onnxruntime as ort
    import torch

    def diagnostic(path):
        graph = onnx.load(str(path))
        nodes = [n for n in graph.graph.node if n.name.startswith('/stability/')]
        stable = next(n.output[0] for n in nodes if n.op_type == 'GreaterOrEqual')
        sums = {n.output[0] for n in nodes if n.op_type == 'ReduceSum'}
        counts = [n for n in nodes if n.op_type == 'Cast' and n.input[0] in sums]
        if len(counts) != 2 or any(helper.get_attribute_value(n.attribute[0]) != TensorProto.FLOAT for n in counts):
            raise AssertionError('Stability pixel counts must cast to float32')
        for name, dtype in [(stable, TensorProto.BOOL)] + [(n.output[0], TensorProto.FLOAT) for n in counts]:
            graph.graph.output.append(helper.make_tensor_value_info(name, dtype, [1, 1, 1]))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        return ort.InferenceSession(graph.SerializeToString(), opts, providers=['CPUExecutionProvider'])

    a, b = diagnostic(fp32_path), diagnostic(fp16_path)
    # A uniform background is deliberately used here: the textured video can
    # leave enough edge pixels negative to miss the 65,520-pixel regression.
    pixels = torch.tensor([45., 65., 75.]).reshape(1, 3, 1, 1).expand(1, 3, size, size) / 255.
    pixels = ((pixels - torch.tensor(processor['image_mean']).reshape(1, 3, 1, 1)) /
              torch.tensor(processor['image_std']).reshape(1, 3, 1, 1))
    features = vision.run(None, {'pixel_values': pixels.numpy()})
    points = torch.tensor([[[[0., 0.], [float(size), float(size)]]]])
    labels = torch.tensor([[[2, 3]]], dtype=torch.int32)
    full_case = (*(torch.from_numpy(features[i]) for i in (0, 1, 3)), points, labels)
    feed = dict(zip(IO['mask_decoder'][0], [v.numpy() for v in full_case]))
    x, y = a.run(None, feed), b.run(None, feed)
    count = float(x[-1].item())
    overlap = mask_iou(x[0] > 0, y[0] > 0)
    if not all(np.isfinite(v).all() for v in x + y):
        raise AssertionError('Non-finite full-frame stability result')
    if not bool(x[-3].item()) or not np.array_equal(x[-3], y[-3]) or overlap < .97:
        raise AssertionError('fp16 full-frame decoder choice differs from fp32')
    if size == 1024 and min(float(x[-1].item()), float(y[-1].item())) <= 65520:
        raise AssertionError('Full-frame box did not exercise overflowing positive pixel count')
    print(f'STABILITY PASS size={size} positive_pixels={count:.0f} stable={bool(x[-3].item())}'
          f' fp16_choice_equal=True mask_iou={overlap:.8f}', flush=True)
    # Find and verify an actual three-point fallback, rather than assuming a
    # prompt with three labels necessarily takes the unstable-mask branch.
    rng = np.random.default_rng(SEED)
    fallback_iou = None
    for _ in range(32):
        points = torch.from_numpy(rng.uniform(.05, .95, (1, 1, 3, 2)).astype(np.float32) * size)
        labels = torch.tensor([[[1, 1, 0]]], dtype=torch.int32)
        case = (*inputs[:3], points, labels)
        feed = dict(zip(IO['mask_decoder'][0], [v.numpy() for v in case]))
        actual = a.run(None, feed)
        if not bool(actual[-3].item()):
            expected = (reference_outputs(reference, 'mask_decoder', case)
                        if size == 1024 else actual[:5])
            half = b.run(None, feed)
            expected = [v.numpy() if isinstance(v, torch.Tensor) else v for v in expected]
            fallback_iou = min(mask_iou(actual[i] > 0, expected[i] > 0) for i in (0, 1))
            if fallback_iou < .99 or mask_iou(actual[0] > 0, half[0] > 0) < .97:
                raise AssertionError('Three-point stability fallback parity failed')
            if any(np.max(np.abs(actual[i] - expected[i])) > 1e-3 for i in (2, 3, 4)):
                raise AssertionError('Three-point fallback score/pointer parity failed')
            print(f'FALLBACK PASS size={size} three_points=True reference_mask_iou={fallback_iou:.8f}', flush=True)
            break
    if fallback_iou is None:
        raise AssertionError('No three-point stability fallback was exercised')
    return dict(positive_pixels=count, stable=bool(x[-3].item()), fp16_choice_equal=True,
                mask_iou=overlap, three_point_fallback_iou=fallback_iou)


def run_graph(sessions, name, inputs):
    return sessions[name].run(None, dict(zip(IO[name][0], [x.numpy() for x in inputs])))


def reference_features(model, pixels):
    from transformers.models.sam2_video.modeling_sam2_video import Sam2VideoInferenceSession

    state = Sam2VideoInferenceSession(video=pixels, video_height=1024, video_width=1024,
                                      inference_device='cpu', dtype=pixels.dtype)
    # This calls get_image_features and the model's own cache/feature preparation.
    maps, positions = model._prepare_vision_features(state, 0, 1)
    spatial = [f.permute(1, 2, 0).reshape(1, -1, *hw)
               for f, hw in zip(maps, model.backbone_feature_sizes)]
    pos = positions[-1].permute(1, 2, 0).reshape_as(spatial[-1])
    return (*spatial, spatial[-1] + model.no_memory_embedding.reshape(1, 256, 1, 1), pos)


def reference_outputs(model, name, inputs):
    """Only official methods of the fresh 1024px model supply expected values."""
    import torch

    if name == 'vision_encoder':
        return reference_features(model, inputs[0])
    if name == 'mask_decoder':
        f0, f1, cond, points, labels = inputs
        multi = int((labels != -1).sum()) <= 1
        result = model._single_frame_forward(image_embeddings=[f0, f1, cond],
                                             input_points=points, input_labels=labels,
                                             multimask_output=multi)
        iou = result.iou_scores.max(-1).values if multi else result.iou_scores[..., 0]
        return (result.pred_masks, result.high_res_masks, iou.reshape(1, 1),
                result.object_score_logits, result.object_pointer)
    if name == 'memory_encoder':
        feats, mask, score, binary = inputs
        captured = []

        def observe_memory(module, args, output):
            # Retain the tensor (not a clone): the official method adds its
            # occlusion embedding in place before the storage-only bf16 cast.
            captured.append(output[0])

        hook = model.memory_encoder.register_forward_hook(observe_memory)
        try:
            stored, pos = model._encode_new_memory(feats.flatten(2).permute(2, 0, 1),
                                                   mask, score, bool(binary))
        finally:
            hook.remove()
        full = captured[0].flatten(2).permute(2, 0, 1)
        # Check the method's returned storage too, without imposing bf16
        # rounding on the pack's intentional float32 memory boundary.
        if not torch.equal(full.to(torch.bfloat16), stored):
            raise AssertionError('Reference memory storage is not the observed fp32 memory')
        return full, pos
    if name == 'memory_attention':
        current, pos, memory, memory_pos = inputs
        output = model.memory_attention(current_vision_features=current, memory=memory,
                                        current_vision_position_embeddings=pos,
                                        memory_posision_embeddings=memory_pos, num_object_pointer_tokens=64)
        return (output.squeeze(1).transpose(1, 2).reshape(1, 256, 64, 64),)
    if name == 'pointer_tpos':
        offsets = list(range(16))
        if not torch.allclose(inputs[0], torch.tensor(offsets) / 15.):
            raise AssertionError('Unexpected pointer test offsets')
        _, pos = model._process_object_pointers(offsets, [torch.zeros(1, 256) for _ in offsets],
                                                16, 1, 256, torch.device('cpu'))
        return (pos[::4, 0],)
    raise ValueError(name)


def check_graphs(model, examples, sessions, baseline, precision, size):
    import numpy as np
    import torch

    worst, worst_iou = 0., 1.
    occluded = False
    cascaded_features = run_graph(sessions, 'vision_encoder', examples['vision_encoder'])
    for name, sess in sessions.items():
        cases = [examples[name]]
        if name == 'mask_decoder':
            # One, multiple, box corners, negative and padding, including all
            # padding (the trace_ai propagation prompt). N really is dynamic.
            for labels in ([1, 1, 0], [2, 3], [2, 3, 1], [1, 0], [-1], [1, -1, -1], [0, 0, 0, 0]):
                points = torch.tensor([[[[.18, .30], [.47, .60], [.32, .45], [.8, .8]]]])[:, :, :len(labels)]
                points = points * examples['vision_encoder'][0].shape[-1]
                cases.append((*examples[name][:3], points, torch.tensor([[labels]], dtype=torch.int32)))
            full_box = torch.tensor([[[[0., 0.], [float(size), float(size)]]]])
            cases.append((*examples[name][:3], full_box, torch.tensor([[[2, 3]]], dtype=torch.int32)))
            # Deterministic absent-object features; no reference weights,
            # methods or logits are patched to manufacture the occluded branch.
            cases.append((*(torch.zeros_like(x) for x in examples[name][:3]),
                          torch.zeros(1, 1, 3, 2), torch.zeros(1, 1, 3, dtype=torch.int32)))
        if name == 'memory_encoder':
            for score in (10., 0., -10.):
                for binary in (0., 1.):
                    cases.append((*examples[name][:2], torch.tensor([[score]]), torch.tensor(binary)))
        for case_idx, inputs in enumerate(cases):
            reference = (reference_outputs(model, name, inputs) if baseline is None else
                         run_graph(baseline, name, inputs))
            if not isinstance(reference, (tuple, list)):
                reference = (reference,)
            outputs = run_graph(sessions, name, inputs)
            if len(outputs) != len(reference) or len(outputs) != len(IO[name][1]):
                raise AssertionError(f'{name}: output count mismatch')
            if name == 'mask_decoder' and float(reference[3].reshape(-1)[0]) <= 0:
                occluded = True
                if not np.all(outputs[0] == -1024.) or not np.all(outputs[1] == -1024.):
                    raise AssertionError('Occluded masks must equal the no-object score')
                pointer = model.no_object_pointer.detach().numpy().reshape(1, 1, 256)
                if not np.allclose(outputs[4], pointer, atol=1e-3 if precision == 'fp32' else .01):
                    raise AssertionError('Occluded object pointer was not blended to no-object pointer')
            for label, actual, expected in zip(IO[name][1], outputs, reference):
                expected = expected.numpy() if isinstance(expected, torch.Tensor) else expected
                if actual.shape != expected.shape or actual.dtype != expected.dtype:
                    raise AssertionError(f'{name}/{label}: shape or dtype mismatch')
                if not np.isfinite(actual).all():
                    raise AssertionError(f'{name}/{label}: non-finite output')
                error = float(np.max(np.abs(actual - expected)))
                is_mask = label in ('low_res_mask', 'high_res_mask')
                overlap = mask_iou(actual > 0, expected > 0) if is_mask else None
                if not is_mask:
                    worst = max(worst, error)
                if is_mask:
                    worst_iou = min(worst_iou, overlap)
                print(f'CHECK {name}[{case_idx}]/{label}: max_abs={error:.8g}' +
                      (f' mask_iou={overlap:.8f}' if is_mask else ''), flush=True)
                threshold = .99 if precision == 'fp32' else .97
                if (is_mask and overlap < threshold) or (precision == 'fp32' and not is_mask and error > 1e-3):
                    raise AssertionError(f'{precision} parity failed: {name}/{label}')
            if name == 'mask_decoder' and case_idx < len(cases) - 1:
                # Also accumulate encoder precision error through the decoder.
                cascade = tuple(torch.from_numpy(cascaded_features[i]) for i in (0, 1, 3)) + inputs[3:]
                result = run_graph(sessions, name, cascade)
                expected = reference[1].numpy() if isinstance(reference[1], torch.Tensor) else reference[1]
                overlap = mask_iou(result[1] > 0, expected > 0)
                worst_iou = min(worst_iou, overlap)
                print(f'CHECK cascade[{case_idx}]/high_res_mask: mask_iou={overlap:.8f}', flush=True)
                if overlap < (.99 if precision == 'fp32' else .97):
                    raise AssertionError('Encoder + decoder cascade mask parity failed')
    if not occluded:
        raise AssertionError('Decoder cases did not exercise an absent object')
    return worst, worst_iou


def video_check(model, sessions, pixels, masks, size, reference_pixels, reference_masks, baseline_masks=None):
    """Reimplementation of Segmenter._walk, with no app imports or OpenCV."""
    import numpy as np
    import torch
    from torch.nn import functional as F
    from transformers.models.sam2_video.modeling_sam2_video import Sam2VideoInferenceSession

    def run(name, *args):
        return sessions[name].run(None, dict(zip(IO[name][0], [np.asarray(v, dtype=np.float32)
                                                            if k != 'input_labels' else np.asarray(v, dtype=np.int32)
                                                            for k, v in zip(IO[name][0], args)])))

    def encode(t):
        return run('vision_encoder', pixels[t:t+1].numpy())

    def decode(f, cond, points, labels):
        return run('mask_decoder', f[0], f[1], cond, np.array(points).reshape(1, 1, -1, 2),
                   np.array(labels).reshape(1, 1, -1))

    def memory(f, high, score, binary):
        return run('memory_encoder', f[2], high, np.asarray(score).reshape(1, 1), np.array(binary))

    f = encode(0)
    ys, xs = np.nonzero(masks[0])
    # The analytic disc centre is the Euclidean distance-transform maximum.
    centre = [int(round(.32 * size)), int(round(.45 * size))]
    o = decode(f, f[3], [[xs.min(), ys.min()], [xs.max(), ys.max()], centre], [2, 3, 1])
    tokens, pos = memory(f, (masks[0].astype(np.float32) * 20 - 10)[None, None], [[10.]], 1.)
    mem = {0: (tokens, pos, o[4].reshape(256))}
    predicted = [o[1][0, 0] > 0]
    tpe = model.memory_temporal_positional_encoding.detach().numpy().reshape(7, 64)
    for t in range(1, 12):
        f = encode(t)
        blocks, positions = [mem[0][0]], [mem[0][1] + tpe[6].reshape(1, 1, 64)]
        for d in range(1, 7):
            if t-d in mem and t-d != 0:
                blocks.append(mem[t-d][0])
                positions.append(mem[t-d][1] + tpe[d-1].reshape(1, 1, 64))
        while len(blocks) < 7:
            blocks.append(blocks[-1])
            positions.append(positions[-1])
        ptrs = [(t, mem[0][2])] + [(d, mem[t-d][2]) for d in range(1, 12) if t-d in mem and t-d != 0]
        diffs = np.array([d for d, _ in ptrs], np.float32) / 11.
        diffs = np.concatenate([diffs, np.repeat(diffs[-1:], 16-len(diffs))])
        vec = np.stack([ptr for _, ptr in ptrs])
        vec = np.concatenate([vec, np.repeat(vec[-1:], 16-len(vec), axis=0)])
        ppos = run('pointer_tpos', diffs)[0][:len(ptrs)]
        ppos = np.concatenate([ppos, np.repeat(ppos[-1:], 16-len(ppos), axis=0)])
        cond = run('memory_attention', f[2].reshape(1, 256, -1).transpose(2, 0, 1).copy(),
                   f[4].reshape(1, 256, -1).transpose(2, 0, 1).copy(),
                   np.concatenate(blocks + [vec.reshape(64, 1, 64)]),
                   np.concatenate(positions + [np.repeat(ppos, 4, axis=0).reshape(64, 1, 64)]))[0]
        o = decode(f, cond, [[0., 0.]], [-1])
        tokens, pos = memory(f, o[1], o[3], 0.)
        mem[t] = tokens, pos, o[4].reshape(256)
        predicted.append(o[1][0, 0] > 0)

    # Use the official inference session and propagation API without altering
    # its algorithm or native 1024px resolution. Direct session mask insertion
    # is the processor's final operation.
    state = Sam2VideoInferenceSession(video=reference_pixels, video_height=1024, video_width=1024,
                                      inference_device='cpu', dtype=torch.float32)
    idx = state.obj_id_to_idx(1)
    state.mask_inputs_per_obj[idx][0] = torch.from_numpy(reference_masks[0].astype(np.float32))[None, None]
    state.point_inputs_per_obj[idx].pop(0, None)
    state.obj_with_new_inputs = [1]
    overlaps, precision_overlaps = [], []
    for output in model.propagate_in_video_iterator(state, start_frame_idx=0):
        mask = output.pred_masks.float().reshape(1, 1, *output.pred_masks.shape[-2:])
        mask = F.interpolate(mask, size=(1024, 1024), mode='bilinear', align_corners=False)[0, 0].numpy() > 0
        prediction = F.interpolate(torch.from_numpy(predicted[output.frame_idx].astype(np.float32))[None, None],
                                   size=(1024, 1024), mode='nearest')[0, 0].numpy() > 0
        overlap = mask_iou(prediction, mask)
        overlaps.append(overlap)
        print(f'VIDEO frame={output.frame_idx:02d} iou={overlap:.8f}', flush=True)
        if baseline_masks is not None:
            precision_overlaps.append(mask_iou(predicted[output.frame_idx], baseline_masks[output.frame_idx]))
    if len(overlaps) != 12:
        raise AssertionError('Reference did not propagate all 12 frames')
    mean = float(np.mean(overlaps))
    if mean < .95:
        raise AssertionError(f'Video mean IoU {mean:.8f} < .95')
    precision_min = min(precision_overlaps, default=1.)
    if precision_min < .97:
        raise AssertionError(f'Reduced precision video mask IoU {precision_min:.8f} < .97')
    return mean, predicted, precision_min


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--weights-dir', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--part', choices=('select', 'track'), required=True)
    parser.add_argument('--size', type=int, choices=(512, 1024), required=True)
    parser.add_argument('--weights', choices=('fp32', 'fp16', 'int8'), required=True)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--opset', type=int, default=17)
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args(argv)
    if args.opset < 17 or args.threads < 1:
        parser.error('opset must be >= 17 and threads >= 1')
    # Prevent accidental large model files in the source tree.
    repo = Path(__file__).resolve().parents[2]
    if args.out.resolve().is_relative_to(repo):
        parser.error('--out must be outside the repository')
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    import numpy as np
    import torch
    from transformers import Sam2VideoModel
    from torch.nn import functional as F

    torch.manual_seed(SEED)
    np.random.seed(SEED)
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    model = Sam2VideoModel.from_pretrained(args.weights_dir, local_files_only=True,
                                         attn_implementation='sdpa').eval().float()
    processor = json.loads((args.weights_dir/'preprocessor_config.json').read_text(encoding='utf-8'))
    folder = args.out/args.part
    folder.mkdir(parents=True, exist_ok=True)
    if args.check:
        (args.out/'check.json').unlink(missing_ok=True)
    clean_args = {key: (value.name if isinstance(value, Path) else value) for key, value in vars(args).items()}
    constants = dict(image_size=args.size, image_mean=processor['image_mean'], image_std=processor['image_std'],
                     num_maskmem=model.num_maskmem, max_object_pointers=model.config.max_object_pointers_in_encoder,
                     memory_temporal_positional_encoding=model.memory_temporal_positional_encoding.detach().reshape(7, 64).tolist(),
                     source=dict(repo=MODEL_REPO, revision=REVISION, model_safetensors_sha256=sha256(args.weights_dir/'model.safetensors'),
                                 versions={**{key: importlib.metadata.version(key) for key in
                                              ('torch', 'transformers', 'onnx', 'onnxruntime', 'numpy')},
                                           'python': platform.python_version()},
                                 arguments=clean_args, exporter_sha256=sha256(__file__), seed=SEED))
    (folder/'constants.json').write_text(json.dumps(constants, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    with torch.no_grad():
        modules = wrappers(model, args.size)
        frames, reference_masks = synthetic_clip(1024)
        reference_pixels = torch.from_numpy(np.stack(frames).transpose(0, 3, 1, 2).astype(np.float32) / 255.)
        mean = torch.tensor(processor['image_mean']).reshape(1, 3, 1, 1)
        std = torch.tensor(processor['image_std']).reshape(1, 3, 1, 1)
        reference_pixels = (reference_pixels - mean) / std
        pixels = (reference_pixels if args.size == 1024 else
                  F.interpolate(reference_pixels, size=(args.size, args.size), mode='bilinear', align_corners=False))
        masks = (reference_masks if args.size == 1024 else
                 [F.interpolate(torch.from_numpy(m.astype(np.float32))[None, None], size=(args.size, args.size),
                                mode='nearest')[0, 0].numpy() > 0 for m in reference_masks])
        examples = example_inputs(modules, pixels[:1], args.size)
        names = list(IO) if args.part == 'track' else list(IO)[:2]
        sessions = {}
        for name in names:
            print(f'EXPORT {name} {args.weights} S={args.size}', flush=True)
            path = folder/(name + '.onnx')
            export_graph(modules[name], examples[name], name, path, args.weights, args.opset)
            if args.check:
                sessions[name] = session(path, args.threads)
        if args.check:
            # Never give wrappers() the reference instance or its config.
            reference = Sam2VideoModel.from_pretrained(args.weights_dir, local_files_only=True,
                                                       attn_implementation='sdpa').eval().float()
            if reference.image_size != 1024 or reference.prompt_encoder.input_image_size != 1024:
                raise AssertionError('Reference must retain the checkpoint native resolution')
            auxiliary = args.out/'_check_fp32'
            auxiliary.mkdir(exist_ok=True)
            baseline = {}
            for name in IO:
                if name in sessions and args.weights == 'fp32':
                    baseline[name] = sessions[name]
                else:
                    path = auxiliary/(name + '.onnx')
                    export_graph(modules[name], examples[name], name, path, 'fp32', args.opset)
                    baseline[name] = session(path, args.threads)
                if name not in sessions:
                    sessions[name] = baseline[name]
            independent = None
            if args.size == 1024:
                independent = check_graphs(reference, examples, baseline, None, 'fp32', args.size)
            if args.weights != 'fp32':
                worst, overlap = check_graphs(reference, examples, sessions, baseline, args.weights, args.size)
            elif independent is not None:
                worst, overlap = independent
            else:
                worst, overlap = None, None  # No native 512px model exists.
            fp32_decoder = folder/'mask_decoder.onnx' if args.weights == 'fp32' else auxiliary/'mask_decoder.onnx'
            fp16_decoder = folder/'mask_decoder.onnx' if args.weights == 'fp16' else auxiliary/'mask_decoder_fp16.onnx'
            if args.weights != 'fp16':
                export_graph(modules['mask_decoder'], examples['mask_decoder'], 'mask_decoder',
                             fp16_decoder, 'fp16', args.opset)
            stability = stability_check(fp32_decoder, fp16_decoder, examples['mask_decoder'], args.threads, args.size,
                                        reference, baseline['vision_encoder'], processor)
            baseline_mean, baseline_masks, _ = video_check(reference, baseline, pixels, masks, args.size,
                                                            reference_pixels, reference_masks)
            if args.weights == 'fp32':
                mean_iou, precision_min = baseline_mean, 1.
            else:
                mean_iou, _, precision_min = video_check(reference, sessions, pixels, masks, args.size,
                                                          reference_pixels, reference_masks, baseline_masks)
            report = dict(part=args.part, size=args.size, weights=args.weights, worst_feature_difference=worst,
                          worst_mask_iou=overlap, video_mean_iou=mean_iou,
                          independent_fp32=independent, fp32_video_mean_iou=baseline_mean,
                          precision_video_min_iou=precision_min, stability=stability, passed=True,
                          thresholds=dict(fp32_feature_max_abs=1e-3, fp32_mask_iou=.99,
                                          reduced_precision_mask_iou=.97, video_mean_iou=.95),
                          exporter_sha256=sha256(__file__), reference_size=1024,
                          files={p.name: p.stat().st_size for p in sorted(folder.iterdir()) if p.is_file()})
            (args.out/'check.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            print('SUMMARY ' + json.dumps(report, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()
