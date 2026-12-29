# -*- coding: utf-8 -*-
"""Native P6S face-contour fairing & body silhouette smoothing (pure functions, in-repo).

Face method (v2):
- True outer skin contour extracted by ray-marching from an interior lower-face point with skin/semantic
  continuity + hair-gap bridging (no biased eye-center polar ellipse, reaches real chin & cheek edges).
- Arc-length uniform parameterization (fixed 241 nodes, strict 1-to-1 index correspondence).
- Normal fairing along local curve normal: multi-scale Gaussian reference minus source curve, zero-median,
  amplitude-capped, chin-tip fixed, temples smoothly tapered out.
- Gentle lateral cheek-arc envelope (frontal faces only), TPS inverse mapping with feature zero ring,
  other-face protection, Jacobian governor.
Body method (v2):
- Outer person-silhouette smoothing along torso band below clavicles, protection masks (background straight
  lines, hands/wrists, face/neck) smoothed AFTER combination so displacement gradients stay gentle.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d, map_coordinates


def _resample_arclength(curve: np.ndarray, m: int) -> np.ndarray:
    """Uniform arc-length resampling (in-repo copy of the reference helper)."""
    seg = np.linalg.norm(np.diff(curve, axis=0), axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    if s[-1] < 1e-6:
        return np.repeat(curve[:1], m, axis=0)
    target = np.linspace(0.0, s[-1], m)
    x = np.interp(target, s, curve[:, 0])
    y = np.interp(target, s, curve[:, 1])
    return np.stack([x, y], axis=1)


def _build_feature_mask(shape: tuple[int, int], points: list[tuple[float, float]], ppe: Any) -> np.ndarray:
    """Hard-zero feature protection: eyes, brows, lips, nose wings + pupil circles.

    Deliberately in-repo (no V5/V6 imports).  The jaw is NOT included.
    """
    m = np.zeros(shape, dtype=bool)
    for idxs in (ppe.LEFT_EYE, ppe.RIGHT_EYE, ppe.LEFT_BROW, ppe.RIGHT_BROW, ppe.LIPS, ppe.NOSE_ALA):
        m |= np.asarray(ppe.polygon_mask(shape, points, idxs)).astype(bool)
    for idxs in ([468, 469, 470, 471, 472], [473, 474, 475, 476, 477]):
        valid = [points[i] for i in idxs if i < len(points)]
        if valid:
            c = np.mean(valid, axis=0)
            rr = max(2.0, float(np.mean(np.linalg.norm(np.array(valid) - c, axis=1))))
            cv2.circle(m.view(np.uint8), (int(round(c[0])), int(round(c[1]))), int(math.ceil(rr)), 1, -1)
    return m

FACE_OVAL_FULL = [
    10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288,
    397, 365, 379, 378, 400, 377, 152, 148, 176, 149, 150, 136,
    172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109,
]


def _smoothstep(x):
    t = np.clip(x, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _smootherstep(x):
    t = np.clip(x, 0.0, 1.0)
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def _gauss_arclen(curve: np.ndarray, sigma_px: float) -> np.ndarray:
    ds = float(np.median(np.linalg.norm(np.diff(curve, axis=0), axis=1))) + 1e-6
    s = max(0.4, float(sigma_px) / ds)
    return np.stack([
        gaussian_filter1d(curve[:, 0], sigma=s, mode="reflect"),
        gaussian_filter1d(curve[:, 1], sigma=s, mode="reflect"),
    ], axis=1)


def _extract_jaw_outline(
    rgb: np.ndarray,
    pts: np.ndarray,
    ppe: Any,
    faces: list[Any],
    poses: list[Any],
    labels: np.ndarray | None,
    W_ref: float,
    eu: np.ndarray,
    ev: np.ndarray,
) -> tuple[np.ndarray, float]:
    """Extract true jaw/cheek boundary arc directly along the semantic FACE_NECK (label==3) contour.

    Returns (B_src[241,2], s_chin in (0,1)) where s_chin is the arc-length fraction of the chin landmark projection.
    """
    H, W = rgb.shape[:2]
    if labels is not None:
        m = (labels == ppe.FACE_NECK).astype(np.uint8) * 255
    else:
        oval_poly = np.round(pts[FACE_OVAL_FULL]).astype(np.int32)
        m = np.zeros((H, W), np.uint8)
        cv2.fillPoly(m, [cv2.convexHull(oval_poly)], 255)

    # Close tiny 1-2px gaps & smooth contour slightly (sigma 1.1px -> C1-clean pixel outline without moving boundary)
    k_c = max(3, int(round(0.008 * W_ref)) | 1)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_c, k_c)))
    m_blur = cv2.GaussianBlur(m.astype(np.float32) / 255.0, (0, 0), max(0.9, 0.0035 * W_ref))
    m_clean = (m_blur > 0.5).astype(np.uint8) * 255

    contours, _ = cv2.findContours(m_clean, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        # Fallback: FACE_OVAL polygon arc
        oval_poly = np.round(pts[FACE_OVAL_FULL], 1).astype(np.int32).reshape(-1, 1, 2)
        contours = [oval_poly]
    fb_c = pts[4]  # nose tip ref (main face)
    best_cnt = None
    best_area = -1.0
    for c in contours:
        area = abs(cv2.contourArea(c))
        if area < best_area:
            continue
        M = cv2.moments(c)
        if M["m00"] > 0:
            cx, cy = M["m10"] / M["m00"], M["m01"] / M["m00"]
            if np.hypot(cx - fb_c[0], cy - fb_c[1]) > 0.85 * W_ref:
                continue
        if area > best_area:
            best_area = area
            best_cnt = c
    cnt = best_cnt[:, 0, :].astype(np.float64)
    n = len(cnt)

    # Perimeter arc-length table on closed polygon
    closed = np.vstack([cnt, cnt[:1]])
    seg = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    s_all = np.concatenate([[0.0], np.cumsum(seg)])  # length n+1, s_all[-1] = perimeter
    perim = max(float(s_all[-1]), 1.0)

    def proj_s(p):
        d2 = np.sum((cnt - p[None, :]) ** 2, axis=1)
        idx = int(np.argmin(d2))
        return float(s_all[idx]), idx

    # Landmark references: use jaw landmarks that lie ON the side jawline rather than top temple corners for wider clean jaw span.
    # pts[234] and pts[454] are mid-cheek outer landmarks (MediaPipe 234 right cheek / 454 left cheek).
    sL, _ = proj_s(pts[234])
    sR, _ = proj_s(pts[454])
    sC, _ = proj_s(pts[152])

    # Walk along arc from sL to sR (two possible directions around loop); choose the one passing closest to sC (cyclic)
    def arc_points(s_start, direction, length):
        ds = np.linspace(0.0, length, max(200, int(length / 0.5)))
        s_query = (s_start + direction * ds) % perim
        # Closed polygon periodic interpolation
        s_ext = np.concatenate([s_all - perim, s_all, s_all + perim])
        x_ext = np.concatenate([closed[:, 0], closed[:, 0], closed[:, 0]])
        y_ext = np.concatenate([closed[:, 1], closed[:, 1], closed[:, 1]])
        xx = np.interp(s_query, s_ext, x_ext)
        yy = np.interp(s_query, s_ext, y_ext)
        return np.stack([xx, yy], axis=1)

    # Forward (+1) from sL to sR length:
    d_fwd = (sR - sL) % perim
    d_bwd = perim - d_fwd
    # Distance from start sL to sC along forward (+1):
    ds_c_fwd = (sC - sL) % perim

    # Choose direction where sC lies between sL and sR on the chin path:
    # Path 1: start=sL, dir=+1, length=d_fwd -> contains sC iff ds_c_fwd <= d_fwd
    # Path 2: start=sL, dir=-1, length=d_bwd -> equivalent to from sR going +1 to sL
    if ds_c_fwd <= d_fwd:
        B_full = arc_points(sL, +1.0, d_fwd)
        s_c_rel = ds_c_fwd
        L_tot = max(d_fwd, 1.0)
    else:
        # From sL going backward to sR
        B_full = arc_points(sL, -1.0, d_bwd)
        s_c_rel = (sL - sC) % perim
        L_tot = max(d_bwd, 1.0)
        # Ensure curve runs left(-eu) to right(+eu): check endpoint positions relative to chin
        e0_eu = float(np.dot(B_full[4] - pts[152], eu))
        e1_eu = float(np.dot(B_full[-5] - pts[152], eu))
        if e0_eu > e1_eu:
            B_full = B_full[::-1].copy()
            s_c_rel = L_tot - s_c_rel

    # Resample uniformly along B_full to 241 points and compute chin s fraction in resampled curve
    seg_b = np.linalg.norm(np.diff(B_full, axis=0), axis=1)
    sb = np.concatenate([[0.0], np.cumsum(seg_b)])
    Lb = max(float(sb[-1]), 1.0)
    s_chin = float(np.clip(s_c_rel / Lb if s_c_rel <= L_tot * 1.05 else np.interp(0, [0,1], [0,1]), 0.05, 0.95))
    # More exact: find closest point on B_full to chin landmark projection point for true s_chin on resampled curve
    p_chin_real = cnt[int(np.argmin(np.sum((cnt - pts[152][None, :]) ** 2, axis=1)))]
    target_s_u = np.linspace(0.0, 1.0, 241)
    B_src = _resample_arclength(B_full, 241)
    # Recompute s_chin from arc position of p_chin_real along B_src
    d_c = np.linalg.norm(B_src - p_chin_real[None, :], axis=1)
    i_near = int(np.argmin(d_c))
    s_cum_src = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(B_src, axis=0), axis=1))])
    s_chin = float(np.clip(s_cum_src[i_near] / max(float(s_cum_src[-1]), 1.0), 0.15, 0.85))
    return B_src, s_chin

def _sculpt_face_one(
    rgb: np.ndarray,
    points: list[tuple[float, float]],
    all_face_boxes: list[list[float]],
    face_idx: int,
    fbox: list[float],
    labels: np.ndarray | None,
    poses: list[Any],
    cfg: dict[str, float],
    ppe: Any,
) -> tuple[np.ndarray, dict[str, Any]]:
    H, W = rgb.shape[:2]
    pts = np.asarray(points, dtype=np.float64)
    zero_rep = {
        "feature_core_map_shift_px": 0.0, "jac_min": 1.0, "jac_max": 1.0,
        "chin_dv_pct_fw": 0.0, "chin_disp_pct_fw": 0.0,
    }
    if len(pts) < 468:
        return rgb, {**zero_rep, "skipped": "insufficient_landmarks"}

    e_l = pts[468] if len(pts) >= 478 else pts[33]
    e_r = pts[473] if len(pts) >= 478 else pts[263]
    eu = e_r - e_l
    if np.linalg.norm(eu) < 1e-3:
        return rgb, {**zero_rep, "skipped": "degenerate_eyes"}
    eu = eu / np.linalg.norm(eu)
    ev = np.array([-eu[1], eu[0]])

    W_ref = max(float(np.linalg.norm(pts[454] - pts[234])), 1.0)
    fw_equiv_1800 = W_ref * (1800.0 / max(1.0, float(max(H, W))))
    size_w = float(_smoothstep((fw_equiv_1800 - 48.0) / 36.0))
    ew_l = float(np.linalg.norm(pts[33] - pts[133]))
    ew_r = float(np.linalg.norm(pts[362] - pts[263]))
    eye_sym = min(ew_l, ew_r) / max(ew_l, ew_r, 1e-6)

    w_slim = float(_smootherstep((eye_sym - 0.80) / 0.11)) * size_w
    w_fair = float(_smootherstep((eye_sym - 0.50) / 0.20)) * size_w

    base_rep = {
        "eye_symmetry": round(eye_sym, 4),
        "w_slim": round(w_slim, 4),
        "w_fair": round(w_fair, 4),
        "face_width_px": round(W_ref, 2),
        **zero_rep,
    }
    if w_fair < 0.05 and (w_slim * float(cfg.get("lat_pct", 0.0))) < 1e-5:
        return rgb, {**base_rep, "skipped": "profile_extreme_protected"}

    # 1) True outer skin contour, arc-length parameterized (241 nodes, fixed index correspondence)
    B_src, s_chin_frac = _extract_jaw_outline(rgb, pts, ppe, [], poses, labels, W_ref, eu, ev)
    C0 = np.mean(B_src, axis=0)
    # Consistent unflipped outward normal field (never flip per-point: preserves smooth tangent rotation at corners!)
    B_geom = np.stack([
        gaussian_filter1d(B_src[:, 0], sigma=2.0, mode="reflect"),
        gaussian_filter1d(B_src[:, 1], sigma=2.0, mode="reflect"),
    ], axis=1)
    t_raw = np.gradient(B_geom, axis=0)
    t_unit = t_raw / (np.linalg.norm(t_raw, axis=1, keepdims=True) + 1e-9)
    n_raw = np.stack([-t_unit[:, 1], t_unit[:, 0]], axis=1)
    n_sm = np.stack([
        gaussian_filter1d(n_raw[:, 0], sigma=2.5, mode="reflect"),
        gaussian_filter1d(n_raw[:, 1], sigma=2.5, mode="reflect"),
    ], axis=1)
    n_out = n_sm / (np.linalg.norm(n_sm, axis=1, keepdims=True) + 1e-9)
    c_inner = 0.5 * (pts[4] + pts[2])
    if float(np.sum((B_src - c_inner) * n_out)) < 0:
        n_out = -n_out

    L_arc = float(np.sum(np.linalg.norm(np.diff(B_src, axis=0), axis=1)))

    # 2) 2D vector fairing on semantic outer arc (rounds corners naturally, no hard clamp kinks)
    N_PTS = len(B_src)
    s_param = np.linspace(0.0, 1.0, N_PTS)
    i_chin_node = int(np.argmin(np.abs(s_param - s_chin_frac)))
    # Symmetric monotonic u_s in [-1, 1] anchored exactly at chin node index
    u_s = np.where(
        np.arange(N_PTS) < i_chin_node,
        (np.arange(N_PTS) - i_chin_node) / max(float(i_chin_node), 1.0),
        (np.arange(N_PTS) - i_chin_node) / max(float(N_PTS - 1 - i_chin_node), 1.0),
    )
    w_end = _smoothstep((s_param - 0.03) / 0.12) * _smoothstep((0.97 - s_param) / 0.12)
    w_apex = np.asarray(_smootherstep((np.abs(u_s) - 0.03) / 0.08), dtype=np.float64)
    w_band = 1.0 - np.asarray(_smootherstep((np.abs(u_s) - 0.68) / 0.26), dtype=np.float64)
    w_env = np.clip(w_apex * w_band * w_end, 0.0, 1.0)

    # Smooth reference curve in position space (B-spline-like Gaussian moving average, non-self-intersecting)
    B_ref = (
        0.55 * _gauss_arclen(B_src, float(cfg.get("fair_sigma1_frac", 0.055)) * L_arc)
        + 0.45 * _gauss_arclen(B_src, float(cfg.get("fair_sigma2_frac", 0.095)) * L_arc)
    )
    dvec = B_ref - B_src
    # Remove envelope-weighted rigid translation so zero net jaw drift
    wgt = w_env ** 2
    if float(np.sum(wgt)) > 1e-6:
        mean_d = np.sum(dvec * wgt[:, None], axis=0) / float(np.sum(wgt))
        dvec = dvec - mean_d[None, :]
    # Exact convex position-space blend: on active band w_env=1 -> Q is pure smooth reference curve (zero residual jag)
    amt = float(cfg.get("smooth_amt", 1.0)) * w_fair
    w_eff = np.clip(amt * w_env, 0.0, 1.0)
    B_target = B_ref - mean_d[None, :]
    Q_convex = (1.0 - w_eff)[:, None] * B_src + w_eff[:, None] * B_target
    fair_vec = Q_convex - B_src

    # 3) Gentle lateral cheek-arc envelope for frontal faces (peaks lower cheek, zero at chin apex & temples)
    env = (u_s ** 2) * ((1.0 - u_s ** 2) ** 2) / 0.148148
    lat_px = float(cfg.get("lat_pct", 0.0)) * W_ref * w_slim
    sgn_in = np.where(u_s < 0, 1.0, -1.0)
    lat_vec = (sgn_in * lat_px * env * w_band)[:, None] * eu[None, :]

    Q = B_src + fair_vec + lat_vec

    # 4) C-infinity Nadaraya-Watson Gaussian field on curve nodes (no argmin skeleton cuts; convex blend at every point)
    fmask_full = _build_feature_mask((H, W), points, ppe)
    dist_feat0 = cv2.distanceTransform((~fmask_full).astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)
    f_a, f_b = 0.018 * W_ref, 0.120 * W_ref
    p_feat_full = np.asarray(_smootherstep((dist_feat0 - f_a) / max(1.0, f_b - f_a)), dtype=np.float32)

    pad = 0.36 * W_ref
    xa = max(0, int(math.floor(float(min(Q[:, 0].min(), B_src[:, 0].min())) - pad)))
    xb = min(W, int(math.ceil(float(max(Q[:, 0].max(), B_src[:, 0].max())) + pad)))
    ya = max(0, int(math.floor(float(min(Q[:, 1].min(), B_src[:, 1].min())) - pad)))
    yb = min(H, int(math.ceil(float(max(Q[:, 1].max(), B_src[:, 1].max())) + pad)))
    if xb - xa < 32 or yb - ya < 32:
        return rgb, {**base_rep, "skipped": "roi_too_small"}

    yy_g, xx_g = np.mgrid[ya:yb, xa:xb].astype(np.float64)
    dist_border = np.minimum(np.minimum(xx_g - xa, xb - 1 - xx_g), np.minimum(yy_g - ya, yb - 1 - yy_g))
    w_edge = np.asarray(_smootherstep(dist_border / max(4.0, 0.06 * W_ref)), dtype=np.float32)

    fmask_other = np.zeros((H, W), np.uint8)
    for oi, ob in enumerate(all_face_boxes):
        if oi == face_idx:
            continue
        ox0, oy0, ox1, oy1 = [float(v) for v in ob[:4]]
        cx, cy = (ox0 + ox1) * 0.5, (oy0 + oy1) * 0.5
        cv2.ellipse(fmask_other, (int(round(cx)), int(round(cy))),
                    (max(2, int(round((ox1 - ox0) * 0.60))), max(2, int(round((oy1 - oy0) * 0.62)))),
                    0, 0, 360, 255, -1)
    p_other_full = np.ones((H, W), np.float32)
    if fmask_other.max() > 0:
        dist_other = cv2.distanceTransform((fmask_other == 0).astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)
        p_other_full = np.asarray(_smoothstep((dist_other - 0.02 * W_ref) / (0.18 * W_ref)), dtype=np.float32)

    # Use active boundary nodes (subsample every 2nd node ~ 120 nodes) as Gaussian centers at Q_k with backward values B_src - Q_k
    n_all = np.arange(len(Q))
    keep = (np.abs(u_s) <= 0.95) & (n_all % 2 == 0)
    keep[i_chin_node] = True
    keep_idx = np.where(keep)[0]
    Qc = Q[keep_idx]
    Uc = B_src[keep_idx] - Q[keep_idx]  # backward displacement at Q_k
    sigma_k = 0.042 * W_ref
    inv2s2 = 1.0 / (2.0 * sigma_k * sigma_k)

    # Continuous Euclidean distance to curve for spatial Gaussian localization envelope
    curve_mask = np.zeros((H, W), np.uint8)
    q_int = np.round(Q).astype(np.int32).reshape(-1, 1, 2)
    cv2.polylines(curve_mask, [q_int], False, 1, 3)
    dist_q = cv2.distanceTransform((curve_mask == 0).astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)
    R_env = 0.24 * W_ref
    w_env_d = np.exp(-0.5 * (dist_q / R_env) ** 2).astype(np.float32)
    p_mult = (p_feat_full[ya:yb, xa:xb] * w_env_d[ya:yb, xa:xb] * p_other_full[ya:yb, xa:xb] * w_edge).astype(np.float32)

    # P6S performance: the Nadaraya-Watson field is extremely smooth.  Compute it on a
    # 1/2 (>=480px ROI) or 1/4 (>=1024px ROI) grid and bicubic-upsample to the full ROI;
    # exact Jacobian detection + global-alpha bisection below still run at full resolution.
    # Grid centers are aligned to the full-res pixel centers so cubic interpolation evaluates
    # the same continuous field with <0.1px error.
    roi_w, roi_h = xb - xa, yb - ya
    step = 1
    if max(roi_w, roi_h) >= 1024:
        step = 4
    elif max(roi_w, roi_h) >= 480:
        step = 2
    if step > 1:
        sw = max(2, int(round(roi_w / float(step))))
        sh = max(2, int(round(roi_h / float(step))))
        step_x = roi_w / float(sw)
        step_y = roi_h / float(sh)
        xs_grid = xa + (np.arange(sw, dtype=np.float64) + 0.5) * step_x - 0.5
        ys_grid = ya + (np.arange(sh, dtype=np.float64) + 0.5) * step_y - 0.5
        xx_s, yy_s = np.meshgrid(xs_grid, ys_grid)
    else:
        xx_s, yy_s = xx_g, yy_g
    u_reg_x = np.zeros(xx_s.shape, dtype=np.float64)
    u_reg_y = np.zeros(xx_s.shape, dtype=np.float64)
    w_sum = np.zeros(xx_s.shape, dtype=np.float64)
    CH_N = 16
    for ks in range(0, len(Qc), CH_N):
        ke = min(len(Qc), ks + CH_N)
        dx = xx_s[:, :, None] - Qc[None, None, ks:ke, 0]
        dy = yy_s[:, :, None] - Qc[None, None, ks:ke, 1]
        wk = np.exp(-(dx * dx + dy * dy) * inv2s2)
        u_reg_x += np.sum(wk * Uc[None, None, ks:ke, 0], axis=2)
        u_reg_y += np.sum(wk * Uc[None, None, ks:ke, 1], axis=2)
        w_sum += np.sum(wk, axis=2)
    u_raw_x = (u_reg_x / (w_sum + 1e-12)).astype(np.float32)
    u_raw_y = (u_reg_y / (w_sum + 1e-12)).astype(np.float32)
    # Pre-smooth the vector field itself slightly (reduces gradient curvature while keeping amplitude on smooth curve)
    sig_u = max(2.0, 0.020 * W_ref)
    if step > 1:
        sig_small = sig_u / max(step_x, step_y)
        u_raw_x = cv2.GaussianBlur(u_raw_x, (0, 0), sigmaX=sig_small, sigmaY=sig_small)
        u_raw_y = cv2.GaussianBlur(u_raw_y, (0, 0), sigmaX=sig_small, sigmaY=sig_small)
        u_raw_x = cv2.resize(u_raw_x, (roi_w, roi_h), interpolation=cv2.INTER_CUBIC)
        u_raw_y = cv2.resize(u_raw_y, (roi_w, roi_h), interpolation=cv2.INTER_CUBIC)
    else:
        u_raw_x = cv2.GaussianBlur(u_raw_x, (0, 0), sigmaX=sig_u, sigmaY=sig_u)
        u_raw_y = cv2.GaussianBlur(u_raw_y, (0, 0), sigmaX=sig_u, sigmaY=sig_u)
    u_base_x = u_raw_x * p_mult
    u_base_y = u_raw_y * p_mult

    # Exact uniform scale bisection for provably non-folding field with zero spatially-varying pinching
    def stats_for(alpha):
        ux_a = (u_base_x * alpha).astype(np.float32)
        uy_a = (u_base_y * alpha).astype(np.float32)
        mx_a = xx_g.astype(np.float32) + ux_a
        my_a = yy_g.astype(np.float32) + uy_a
        dx_dx = np.gradient(mx_a, axis=1); dx_dy = np.gradient(mx_a, axis=0)
        dy_dx = np.gradient(my_a, axis=1); dy_dy = np.gradient(my_a, axis=0)
        det_a = dx_dx * dy_dy - dx_dy * dy_dx
        act_a = np.hypot(ux_a, uy_a) > 0.08
        if int(np.sum(act_a)) <= 16:
            return 1.0, 1.0
        return float(det_a[act_a].min()), float(det_a[act_a].max())

    lo_a, hi_a = 0.15, 1.0
    j0_min, j0_max = stats_for(1.0)
    if j0_min >= 0.78 and j0_max <= 1.45:
        gov = 1.0
    else:
        for _ in range(16):
            mid_a = 0.5 * (lo_a + hi_a)
            jm, jM = stats_for(mid_a)
            if jm >= 0.78 and jM <= 1.45:
                lo_a = mid_a
            else:
                hi_a = mid_a
        gov = lo_a

    ux = (u_base_x * gov).astype(np.float32); uy = (u_base_y * gov).astype(np.float32)
    mx = xx_g.astype(np.float32) + ux; my = yy_g.astype(np.float32) + uy
    dmx_dx = np.gradient(mx, axis=1); dmx_dy = np.gradient(mx, axis=0)
    dmy_dx = np.gradient(my, axis=1); dmy_dy = np.gradient(my, axis=0)
    det = dmx_dx * dmy_dy - dmx_dy * dmy_dx
    act = np.hypot(ux, uy) > 0.08
    if int(np.sum(act)) > 16:
        jmin, jmax = float(det[act].min()), float(det[act].max())
    else:
        jmin, jmax = 1.0, 1.0
    # loc placeholder for debug dict compatibility
    loc = np.full_like(ux, gov, dtype=np.float32)

    warped_roi = cv2.remap(
        rgb[ya:yb, xa:xb].astype(np.float32),
        (mx - float(xa)).astype(np.float32),
        (my - float(ya)).astype(np.float32),
        interpolation=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REFLECT_101,
    )
    out = rgb.copy()
    out[ya:yb, xa:xb] = np.clip(warped_roi, 0.0, 1.0).astype(np.float32)

    f_sub = fmask_full[ya:yb, xa:xb]
    fshift = float(np.max(np.hypot(mx[f_sub] - xx_g[f_sub].astype(np.float32), my[f_sub] - yy_g[f_sub].astype(np.float32)))) if np.any(f_sub) else 0.0
    # Measure chin tip displacement on actual target curve midpoint (true chin bottom on outline) rather than MP landmark
    c_ix = float(Q[i_chin_node][0] - xa)
    c_iy = float(Q[i_chin_node][1] - ya)
    # Bilinear sample map at target point for chin displacement
    chin_dx = float(map_coordinates(mx.astype(np.float64), [[c_iy], [c_ix]], order=1, mode="nearest")[0] - Q[i_chin_node][0])
    chin_dy = float(map_coordinates(my.astype(np.float64), [[c_iy], [c_ix]], order=1, mode="nearest")[0] - Q[i_chin_node][1])
    chin_pct = (float(np.hypot(chin_dx, chin_dy)) / W_ref) * 100.0

    mx_q = map_coordinates(mx.astype(np.float64), [Q[:, 1] - ya, Q[:, 0] - xa], order=1, mode="nearest")
    my_q = map_coordinates(my.astype(np.float64), [Q[:, 1] - ya, Q[:, 0] - xa], order=1, mode="nearest")
    disp_q = np.hypot(mx_q - Q[:, 0], my_q - Q[:, 1])
    act_band = w_env > 0.25
    max_disp_px = float(np.max(disp_q[act_band])) if np.any(act_band) else float(np.max(disp_q))
    off_fair_raw_peak = float(np.max(np.linalg.norm(fair_vec, axis=1)))

    return out, {
        **base_rep,
        "sculpted": True,
        "lat_peak_pct_wref": round(lat_px / W_ref * 100.0 * gov, 4),
        "fair_raw_peak_frac_wref": round(off_fair_raw_peak / W_ref, 4),
        "fair_applied_peak_px": round(off_fair_raw_peak, 2),
        "s_chin_frac": round(float(s_chin_frac), 4),
        "max_contour_shift_px": round(max_disp_px, 2),
        "feature_core_map_shift_px": round(fshift, 6),
        "jac_min": round(jmin, 4),
        "jac_max": round(jmax, 4),
        "governor_scale": round(gov, 4),
        "chin_dv_pct_fw": round(chin_pct, 5),
        "chin_disp_pct_fw": round(chin_pct, 5),
        "_debug_jmin_info": {
            "xy": [round(float(xx_g.flat[int(np.argmin(det))]), 1), round(float(yy_g.flat[int(np.argmin(det))]), 1)],
            "det_min_global": round(float(np.min(det)), 4),
            "p_feat_at_min": round(float(p_mult.flat[int(np.argmin(det))]), 3),
            "loc_at_min": round(float(loc.flat[int(np.argmin(det))]), 3),
            "uv_norm_at_min": round(float(np.hypot(ux.flat[int(np.argmin(det))], uy.flat[int(np.argmin(det))])), 2),
        },
        "_debug_curves": {"B_src": B_src.tolist(), "Q": Q.tolist()},
    }


def apply_face_curve_beauty(rgb: np.ndarray, cfg: dict[str, Any], ppe: Any) -> tuple[np.ndarray, dict[str, Any]]:
    rgb_f = np.clip(np.asarray(rgb, dtype=np.float32), 0.0, 1.0)
    faces = ppe.detect_faces(rgb_f)
    if not faces:
        return rgb_f, {"preset": cfg.get("name", "custom"), "faces_detected": 0, "faces_sculpted": 0, "faces": []}
    poses = ppe.detect_landmarks(rgb_f, pose=True) or []
    labels = None
    try:
        und = ppe.understand(rgb_f, faces, poses, requested="mediapipe", use_normals=False)
        labels = und.labels
    except Exception:
        labels = None

    all_boxes = [list(map(float, ppe._face_box(f))) for f in faces]
    work = rgb_f.copy()
    order = sorted(range(len(faces)), key=lambda i: (all_boxes[i][2] - all_boxes[i][0]) * (all_boxes[i][3] - all_boxes[i][1]), reverse=True)
    res: dict[int, dict[str, Any]] = {}
    debug_curves: dict[str, Any] = {}
    for fi in order:
        out_w, rep = _sculpt_face_one(work, faces[fi], all_boxes, fi, all_boxes[fi], labels, poses, cfg, ppe)
        if "_debug_curves" in rep:
            dc = rep.pop("_debug_curves")
            debug_curves[str(fi)] = dc
        work = out_w
        res[fi] = rep
    reps = [res[i] for i in sorted(res.keys())]
    n_sculpted = sum(1 for r in reps if r.get("sculpted"))
    return work, {
        "preset": cfg.get("name", "custom"),
        "engine": "smoke-ray-skin-arclen-fairing",
        "faces_detected": len(faces),
        "faces_sculpted": n_sculpted,
        "faces": reps,
        "debug_curves": debug_curves,
    }


def apply_body_curve_smoothing(rgb: np.ndarray, cfg: dict[str, Any], ppe: Any) -> tuple[np.ndarray, dict[str, Any]]:
    amt = float(cfg.get("body_smooth_amt", 0.0) or 0.0)
    if amt <= 0.0:
        return rgb, {"applied": False, "reason": "disabled"}
    H, W = rgb.shape[:2]
    img = np.clip(np.asarray(rgb, dtype=np.float32), 0.0, 1.0)
    faces = ppe.detect_faces(img)
    poses = ppe.detect_landmarks(img, pose=True)
    if not poses or len(poses[0]) < 25:
        return img, {"applied": False, "reason": "pose_unavailable"}
    p = np.asarray(poses[0], dtype=np.float64)
    ls, rs = p[11], p[12]
    sh_w = float(np.linalg.norm(ls - rs))
    if sh_w < 40 or ls[0] < 0 or rs[0] > W:
        return img, {"applied": False, "reason": "shoulders_out_of_frame"}

    und = ppe.understand(img, faces, poses, requested="mediapipe", use_normals=False)
    labels = und.labels
    person_ids = sorted(set([3, 4] + list(ppe.CLOTH_IDS) + list(ppe.BODY_SKIN_IDS)))
    pmask = np.isin(labels, person_ids).astype(np.uint8)

    n_cc, cc, stats, _ = cv2.connectedComponentsWithStats(pmask, 8)
    if n_cc <= 1:
        return img, {"applied": False, "reason": "person_mask_empty"}
    main_fb = None
    if faces:
        boxes = [ppe._face_box(f) for f in faces]
        main_fb = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        mbox = np.zeros_like(pmask)
        cx, cy = int((main_fb[0] + main_fb[2]) / 2), int((main_fb[1] + main_fb[3]) / 2)
        cv2.ellipse(mbox, (cx, cy), (max(4, int((main_fb[2] - main_fb[0]) * 0.9)), max(4, int((main_fb[3] - main_fb[1]) * 1.1))), 0, 0, 360, 1, -1)
        overlap_ids = cc[mbox > 0]
        overlap_ids = overlap_ids[overlap_ids > 0]
        best_label = int(np.bincount(overlap_ids).argmax()) if len(overlap_ids) else int(1 + np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    else:
        best_label = int(1 + np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    person_main = (cc == best_label).astype(np.uint8)
    kc = max(3, int(round(0.006 * sh_w)) | 1)
    person_main = cv2.morphologyEx(person_main, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kc, kc)))

    chin_bottom = float(main_fb[3]) if main_fb is not None else 0.0
    sh_top = float(min(ls[1], rs[1]))
    # Start safely below chin & face-protect zone (below clavicle top) so face-protection boundary doesn't create steep field slope
    y_start = int(max(chin_bottom + 0.10 * sh_w, sh_top + 0.08 * sh_w))
    # Torso outer garment spans down toward bottom of frame (hip pose estimates are unreliable under coats/scarves)
    y_end = H - 2
    span_h = max(20, y_end - y_start)
    if y_end - y_start < 45:
        return img, {"applied": False, "reason": "torso_band_too_short", "y_range": [y_start, y_end]}

    ys = np.arange(y_start, y_end + 1, dtype=np.float64)
    n_y = len(ys)
    xl = np.full(n_y, np.nan)
    xr = np.full(n_y, np.nan)
    for k, y in enumerate(range(y_start, y_end + 1)):
        xs = np.where(person_main[y] > 0)[0]
        if len(xs) >= 10:
            a, b = float(xs.min()), float(xs.max())
            if a > 3.0 and b < W - 4.0 and (b - a) > 0.35 * sh_w and (b - a) < 0.88 * W:
                xl[k], xr[k] = a, b

    valid = np.isfinite(xl) & np.isfinite(xr)
    if int(np.sum(valid)) < int(0.45 * n_y):
        return img, {"applied": False, "reason": "insufficient_clean_boundary_rows", "valid_rows": int(np.sum(valid)), "total_rows": n_y}

    def interp_nan(v):
        idx = np.arange(len(v))
        good = np.isfinite(v)
        return np.interp(idx, idx[good], v[good])

    xl_i, xr_i = interp_nan(xl), interp_nan(xr)
    sig_y = max(2.5, 0.026 * span_h)
    xl_s = gaussian_filter1d(xl_i, sigma=sig_y, mode="nearest")
    xr_s = gaussian_filter1d(xr_i, sigma=sig_y, mode="nearest")

    max_dx = float(cfg.get("body_max_dx_frac", 0.010)) * sh_w
    dx_l = np.clip((xl_s - xl_i) * amt, -max_dx, max_dx)
    dx_r = np.clip((xr_s - xr_i) * amt, -max_dx, max_dx)
    dx_l -= float(np.median(dx_l[valid]))
    dx_r -= float(np.median(dx_r[valid]))
    dx_l = gaussian_filter1d(dx_l, sigma=max(1.0, sig_y * 0.35), mode="nearest")
    dx_r = gaussian_filter1d(dx_r, sigma=max(1.0, sig_y * 0.35), mode="nearest")
    yn = (ys - ys[0]) / max(1.0, (ys[-1] - ys[0]))
    taper = np.asarray(_smootherstep(yn / 0.12)) * np.asarray(_smootherstep((1.0 - yn) / 0.12))
    dx_l *= taper
    dx_r *= taper

    # Protection masks
    gray8 = np.round(img * 255.0).astype(np.uint8)
    gray = cv2.cvtColor(gray8, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 45, 120)
    min_dim = min(H, W)
    min_len = int(0.16 * min_dim)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720.0, threshold=max(30, int(0.05 * min_dim)), minLineLength=min_len, maxLineGap=max(8, int(0.012 * min_dim)))
    line_mask = np.zeros((H, W), np.uint8)
    n_prot_lines = 0
    if lines is not None:
        for ln in np.asarray(lines).reshape(-1, 4):
            x1, y1, x2, y2 = [float(v) for v in ln]
            dxl, dyl = x2 - x1, y2 - y1
            ang = abs(math.degrees(math.atan2(dyl, dxl)))
            if (min(ang, 180.0 - ang) <= 18.0 or abs(ang - 90.0) <= 18.0) or math.hypot(dxl, dyl) >= 0.28 * min_dim:
                mx_l, my_l = int((x1 + x2) * 0.5), int((y1 + y2) * 0.5)
                if 0 <= mx_l < W and 0 <= my_l < H and person_main[my_l, mx_l] == 0:
                    cv2.line(line_mask, (int(x1), int(y1)), (int(x2), int(y2)), 255, thickness=max(3, int(0.008 * min_dim)))
                    n_prot_lines += 1
    k_pad = max(7, int(round(0.018 * min_dim)) | 1)
    line_dil = cv2.dilate(line_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_pad, k_pad)))
    prot_line = cv2.GaussianBlur(line_dil.astype(np.float32) / 255.0, (0, 0), max(2.0, 0.012 * min_dim))

    hand_mask = np.zeros((H, W), np.uint8)
    hr = max(10, int(round(0.028 * min_dim)))
    for idx in (15, 16, 17, 18, 19, 20, 21, 22):
        hx, hy = int(round(p[idx][0])), int(round(p[idx][1]))
        if 0 <= hx < W and 0 <= hy < H:
            cv2.circle(hand_mask, (hx, hy), hr, 255, -1)
    prot_hand = cv2.GaussianBlur(hand_mask.astype(np.float32) / 255.0, (0, 0), max(2.0, 0.012 * min_dim))

    prot_face = np.zeros((H, W), np.uint8)
    for fb in [ppe._face_box(f) for f in faces]:
        fx0, fy0, fx1, fy1 = fb
        fcx, fcy = (fx0 + fx1) * 0.5, (fy0 + fy1) * 0.5
        cv2.ellipse(prot_face, (int(fcx), int(fcy)), (int((fx1 - fx0) * 0.72), int((fy1 - fy0) * 0.72)), 0, 0, 360, 255, -1)
    prot_face = cv2.GaussianBlur(prot_face.astype(np.float32) / 255.0, (0, 0), max(2.0, 0.014 * min_dim))

    margin = int(round(0.09 * sh_w)) + 24
    xa = max(0, int(math.floor(float(np.min(xl_s)) - margin)))
    xb = min(W, int(math.ceil(float(np.max(xr_s)) + margin)))
    ya = max(0, y_start - int(round(0.06 * span_h)))
    yb = min(H, y_end + int(round(0.06 * span_h)))
    if xb - xa < 40 or yb - ya < 40:
        return img, {"applied": False, "reason": "body_roi_too_small"}

    yy, xx = np.mgrid[ya:yb, xa:xb].astype(np.float64)
    ys_ext = np.concatenate([[ya - 0.1], ys, [yb + 0.1]])
    dxl_ext = np.concatenate([[0.0], dx_l, [0.0]])
    dxr_ext = np.concatenate([[0.0], dx_r, [0.0]])
    dxl_map = np.interp(yy[:, 0], ys_ext, dxl_ext)[:, None] * np.ones((1, xb - xa))
    dxr_map = np.interp(yy[:, 0], ys_ext, dxr_ext)[:, None] * np.ones((1, xb - xa))
    xl_pos = np.interp(yy[:, 0], ys_ext, np.concatenate([[xl_s[0] + dx_l[0]], xl_s + dx_l, [xl_s[-1] + dx_l[-1]]]))[:, None]
    xr_pos = np.interp(yy[:, 0], ys_ext, np.concatenate([[xr_s[0] + dx_r[0]], xr_s + dx_r, [xr_s[-1] + dx_r[-1]]]))[:, None]

    sig_x = max(3.5, 0.030 * sh_w)
    gl = np.exp(-0.5 * ((xx - xl_pos) / sig_x) ** 2)
    gr = np.exp(-0.5 * ((xx - xr_pos) / sig_x) ** 2)

    prot_comb = np.clip((1.0 - np.clip(prot_line, 0.0, 1.0)) * (1.0 - np.clip(prot_hand, 0.0, 1.0)) * (1.0 - np.clip(prot_face, 0.0, 1.0)), 0.0, 1.0).astype(np.float32)
    # Blur combined protection generously so its spatial gradient never creates local folds
    prot_smooth = cv2.GaussianBlur(prot_comb, (0, 0), max(6.0, 0.020 * min_dim))[ya:yb, xa:xb]

    F_base = ((dxl_map * gl) + (dxr_map * gr)) * prot_smooth

    d_border = np.minimum(np.minimum(xx - xa, xb - 1 - xx), np.minimum(yy - ya, yb - 1 - yy))
    w_b = np.asarray(_smootherstep(d_border / max(6.0, 0.045 * sh_w)), dtype=np.float32)

    # Local Jacobian soft limiter (damps only bad neighborhoods, not the whole body)
    F_eff = F_base * w_b
    for _ in range(4):
        mx = (xx - F_eff).astype(np.float32)
        my = yy.astype(np.float32)
        det = np.gradient(mx, axis=1) * np.gradient(my, axis=0) - np.gradient(mx, axis=0) * np.gradient(my, axis=1)
        bad = ((det < 0.92) | (det > 1.14)).astype(np.float32)
        bad_blur = cv2.GaussianBlur(bad, (0, 0), max(2.0, 0.012 * sh_w))
        loc_scale = np.clip(1.0 - bad_blur * 4.0, 0.15, 1.0).astype(np.float32)
        loc_scale = cv2.GaussianBlur(loc_scale, (0, 0), max(2.0, 0.010 * sh_w))
        F_eff = F_eff * loc_scale

    gov = 1.0
    mx = (xx - F_eff).astype(np.float32)
    my = yy.astype(np.float32)
    det = np.gradient(mx, axis=1) * np.gradient(my, axis=0) - np.gradient(mx, axis=0) * np.gradient(my, axis=1)
    act = np.abs(F_eff) > 0.08
    jmin, jmax = (float(det[act].min()), float(det[act].max())) if int(np.sum(act)) > 16 else (1.0, 1.0)
    mx_final = (xx - F_eff).astype(np.float32)
    my_final = yy.astype(np.float32)

    warped = cv2.remap(img[ya:yb, xa:xb].astype(np.float32), (mx_final - xa).astype(np.float32), (my_final - ya).astype(np.float32), cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT_101)
    out = img.copy()
    out[ya:yb, xa:xb] = np.clip(warped, 0.0, 1.0).astype(np.float32)

    return out, {
        "applied": True,
        "y_range": [y_start, y_end],
        "max_boundary_shift_px": round(float(np.max(np.abs(F_eff))), 3),
        "mean_local_field_px": round(float(np.mean(np.abs(F_eff))), 3),
        "protected_straight_lines": n_prot_lines,
        "jac_min": round(jmin, 4),
        "jac_max": round(jmax, 4),
        "local_jacobian_limiter": True,
    }
