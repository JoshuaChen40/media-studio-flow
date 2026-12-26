#!/usr/bin/env python3
"""跨平台客製照片單次原檔救援引擎（Windows 10/11 & macOS 通用）。

核心設計原則：
  1. 嚴守「01_raw/ 唯讀保護」與「單次原檔直出」：一律從 01_raw/（或指定原檔）一次完成裁切、降噪、
     線性光白平衡、Filmic 柔肩高光壓縮、局部壓暗、邊緣門控銳化，並以 Pillow JPEG 4:4:4（quality=96）
     單次儲存，杜絕反覆轉存造成的粗糙噪點與色帶。
  2. 真線性光（Linear-Light）Kelvin 白平衡 + Filmic 高光柔肩：專治 2700K 燭光／鎢絲燈暗照一提亮就發黃
     或高光爆掉（R>=250）的問題；自動保留燭火核心不轉青。
  3. 內建 5 種實戰救援預設（存放於 assets_shared/photo_styles/presets.json 的 rescue_presets）：
     - candlelight_rescue : 燭光／微光暗照線性白平衡救援
     - clean_white_stage  : 潔白服裝舞台乾淨自然調色
     - purple_stage_tame  : 抑制舞台紫紅 LED 溢色還原膚色
     - harmonize_blue_led : 調和現場藍紫 LED 與暖燈混光
     - high_iso_silky     : 高 ISO 絲滑 NLM 降噪＋邊緣門控微銳化
  4. 自動產出 BEFORE | AFTER 對比圖與量化健檢指標（R>=250%、G>=250%、LAB a/b、p99 RGB），
     並支援 --sync-qc 同步進 02_qc/fixed/ 與 --revert-soft-delete 退回軟刪除。

用法：
  # 查看所有內建救援預設
  python pipeline/photo_rescue.py --list-presets

  # 從專案 01_raw/ 救援燭光微光照片並輸出至 02_qc/rescued_custom/
  python pipeline/photo_rescue.py --project 2026chrismas --preset candlelight_rescue --files DSC_9561.JPG DSC_9567.JPG

  # 單張高 ISO 裁切 + 絲滑降噪 + 局部燈具壓暗（單次原檔直出）
  python pipeline/photo_rescue.py --input "projects/2026chrismas/01_raw/DSC_9238.JPG" --out "out.jpg" ^
      --preset high_iso_silky --crop 0.165,0.195,0.970,1.0 --spot-darken 0.19,0.065,0.095,0.085,0.38,0.42

  # 若某張救援效果不理想，一鍵退回 02_qc/_soft_deleted/
  python pipeline/photo_rescue.py --project 2026chrismas --revert-soft-delete DSC_9548.JPG
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from media_qc import safe_link_or_pointer, write_report  # noqa: E402
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402
from photo_enhance import load_photo_exif_upright, save_photo  # noqa: E402

BUILTIN_RESCUE_PRESETS: dict[str, dict] = {
    "candlelight_rescue": {
        "label": "燭光／微光暗照線性救援",
        "summary": "真線性光冷調白平衡＋Filmic 高光柔肩＋提亮前 LAB 色彩降噪，救回暗照氛圍且不發黃、不過曝",
        "chroma_d": 9,
        "chroma_sigma": 38.0,
        "luma_sigma": 13.0,
        "nlm_h": 0.0,
        "nlm_color": 0.0,
        "wb_linear_bgr": [1.95, 1.03, 0.78],
        "exposure_ev": 1.65,
        "white_point": 2.7,
        "shoulder_strength": 1.15,
        "shadow_toe": 0.0008,
        "gamma_mid": 1.02,
        "black_point": 0.015,
        "highlight_ceiling": 0.89,
        "lab_a_fine": -2.0,
        "lab_b_fine": -3.5,
        "yellow_sat_tame": 0.75,
        "global_sat": 0.92,
        "purple_tame": 0.0,
        "remove_blue_spill": 0.0,
        "shadow_cool_bgr": [0.016, 0.004, -0.009],
        "vignette": 0.18,
        "edge_sharpen": 0.24,
        "grain": 0.006,
    },
    "clean_white_stage": {
        "label": "潔白服裝舞台乾淨調色",
        "summary": "保護白色服裝純淨度與自然紅潤膚色，輕度線性白平衡與柔和高光壓縮，不套暗調濾鏡",
        "chroma_d": 7,
        "chroma_sigma": 14.0,
        "luma_sigma": 0.0,
        "nlm_h": 0.0,
        "nlm_color": 0.0,
        "wb_linear_bgr": [1.14, 1.01, 0.94],
        "exposure_ev": 0.08,
        "white_point": 3.4,
        "shoulder_strength": 0.92,
        "shadow_toe": 0.0004,
        "gamma_mid": 1.00,
        "black_point": 0.008,
        "highlight_ceiling": 0.94,
        "lab_a_fine": 0.5,
        "lab_b_fine": -1.5,
        "yellow_sat_tame": 0.92,
        "global_sat": 1.00,
        "purple_tame": 0.0,
        "remove_blue_spill": 0.0,
        "shadow_cool_bgr": [0.0, 0.0, 0.0],
        "vignette": 0.08,
        "edge_sharpen": 0.22,
        "grain": 0.0,
    },
    "purple_stage_tame": {
        "label": "舞台紫紅燈光溢色抑制",
        "summary": "選擇性壓抑舞台紫色／洋紅 LED 溢色並還原乾淨膚色與高光細節",
        "chroma_d": 7,
        "chroma_sigma": 18.0,
        "luma_sigma": 0.0,
        "nlm_h": 0.0,
        "nlm_color": 0.0,
        "wb_linear_bgr": [1.06, 1.04, 0.96],
        "exposure_ev": 0.12,
        "white_point": 3.0,
        "shoulder_strength": 1.02,
        "shadow_toe": 0.0005,
        "gamma_mid": 1.00,
        "black_point": 0.010,
        "highlight_ceiling": 0.92,
        "lab_a_fine": -2.2,
        "lab_b_fine": -1.0,
        "yellow_sat_tame": 0.94,
        "global_sat": 0.96,
        "purple_tame": 0.55,
        "remove_blue_spill": 0.0,
        "shadow_cool_bgr": [0.0, 0.0, 0.0],
        "vignette": 0.10,
        "edge_sharpen": 0.22,
        "grain": 0.0,
    },
    "harmonize_blue_led": {
        "label": "藍黃混光牆面色溫調和",
        "summary": "針對現場石牆／背景被藍紫 LED 染色的混光場景，選擇性去藍紫溢色並統一暖木質感",
        "chroma_d": 7,
        "chroma_sigma": 14.0,
        "luma_sigma": 0.0,
        "nlm_h": 0.0,
        "nlm_color": 0.0,
        "wb_linear_bgr": [1.02, 1.00, 0.98],
        "exposure_ev": 0.05,
        "white_point": 3.2,
        "shoulder_strength": 0.95,
        "shadow_toe": 0.0005,
        "gamma_mid": 1.00,
        "black_point": 0.012,
        "highlight_ceiling": 0.93,
        "lab_a_fine": -1.0,
        "lab_b_fine": -1.5,
        "yellow_sat_tame": 0.92,
        "global_sat": 0.98,
        "purple_tame": 0.0,
        "remove_blue_spill": 0.85,
        "shadow_cool_bgr": [0.0, 0.0, 0.0],
        "vignette": 0.14,
        "edge_sharpen": 0.25,
        "grain": 0.0,
    },
    "high_iso_silky": {
        "label": "高 ISO 絲滑降噪＋邊緣微銳化",
        "summary": "專為 ISO 6400–12800 設計：單次原檔 NLM 色彩亮度降噪＋Filmic 防過曝＋Sobel 邊緣門控銳化（不銳化皮膚雜訊）",
        "chroma_d": 0,
        "chroma_sigma": 0.0,
        "luma_sigma": 0.0,
        "nlm_h": 5.5,
        "nlm_color": 10.5,
        "wb_linear_bgr": [1.22, 1.01, 0.90],
        "exposure_ev": -0.04,
        "white_point": 2.0,
        "shoulder_strength": 1.32,
        "shadow_toe": 0.0005,
        "gamma_mid": 1.00,
        "black_point": 0.010,
        "highlight_ceiling": 0.90,
        "lab_a_fine": 0.6,
        "lab_b_fine": -2.2,
        "yellow_sat_tame": 0.94,
        "global_sat": 0.98,
        "purple_tame": 0.0,
        "remove_blue_spill": 0.0,
        "shadow_cool_bgr": [0.0, 0.0, 0.0],
        "vignette": 0.12,
        "edge_sharpen": 0.18,
        "grain": 0.0,
    },
}


def load_rescue_presets(workspace_root: Path) -> dict[str, dict]:
    merged = {k: dict(v) for k, v in BUILTIN_RESCUE_PRESETS.items()}
    p = workspace_root / "assets_shared" / "photo_styles" / "presets.json"
    if p.exists():
        try:
            cfg = json.loads(p.read_text(encoding="utf-8-sig"))
            for k, v in cfg.get("rescue_presets", {}).items():
                if k in merged:
                    merged[k].update(v)
                else:
                    merged[k] = dict(v)
        except Exception:
            pass
    return merged


def srgb_to_linear(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.04045, x / 12.92, np.power(np.maximum((x + 0.055) / 1.055, 0.0), 2.4)).astype(np.float32)


def linear_to_srgb(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(np.maximum(x, 0.0), 1.0 / 2.4) - 0.055).astype(np.float32)


def prelift_denoise(bgr: np.ndarray, chroma_d: int = 9, chroma_sigma: float = 34.0, luma_sigma: float = 12.0) -> np.ndarray:
    """提亮前進行 LAB 色彩與暗部亮度邊緣保留降噪，避免拉高藍色通道時浮出彩噪。"""
    if chroma_d <= 0 or (chroma_sigma <= 0 and luma_sigma <= 0):
        return bgr
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    L, A, B = cv2.split(lab)
    if chroma_sigma > 0:
        A = cv2.bilateralFilter(A, chroma_d, chroma_sigma, chroma_sigma)
        B = cv2.bilateralFilter(B, chroma_d, chroma_sigma, chroma_sigma)
        if chroma_sigma >= 24.0:
            A = cv2.bilateralFilter(A, chroma_d, chroma_sigma * 0.7, chroma_sigma * 1.5)
            B = cv2.bilateralFilter(B, chroma_d, chroma_sigma * 0.7, chroma_sigma * 1.5)
    if luma_sigma > 0:
        L_smooth = cv2.bilateralFilter(L, 7, luma_sigma, luma_sigma)
        dark_w = np.clip((48.0 - L.astype(np.float32)) / 42.0, 0.0, 1.0)
        L = np.clip(
            L.astype(np.float32) * (1.0 - dark_w * 0.72) + L_smooth.astype(np.float32) * (dark_w * 0.72),
            0, 255,
        ).astype(np.uint8)
    return cv2.cvtColor(cv2.merge([L, A, B]), cv2.COLOR_LAB2BGR)


def filmic_tonemap_linear(
    lin: np.ndarray,
    exposure_ev: float,
    white_point: float,
    shadow_toe: float = 0.0008,
    shoulder_strength: float = 1.0,
) -> np.ndarray:
    """線性光空間 Filmic 曝光與柔肩壓縮：保留暗部氛圍並消除高光爆色。"""
    x = lin * float(2.0 ** exposure_ev)
    if shadow_toe > 0:
        x = np.maximum(x - shadow_toe, 0.0)

    luma = 0.0722 * x[:, :, 0] + 0.7152 * x[:, :, 1] + 0.2126 * x[:, :, 2]
    wp2 = float(white_point * white_point)

    mapped_luma = np.clip((luma * (1.0 + luma / wp2)) / (1.0 + luma * shoulder_strength + 1e-6), 0.0, 0.992)
    rgb_luma = x * (mapped_luma / np.maximum(luma, 1e-5))[:, :, None]
    rgb_ch = np.clip((x * (1.0 + x / wp2)) / (1.0 + x * shoulder_strength + 1e-6), 0.0, 0.992)

    hi_blend = np.clip((luma - 0.18) / 0.85, 0.0, 1.0)[:, :, None]
    w_ch = 0.15 + 0.70 * hi_blend
    out = rgb_luma * (1.0 - w_ch) + rgb_ch * w_ch

    # 溫和降低極亮處飽和度，使燭火與受光皮膚呈奶油白而不發螢光黃
    out_luma = (0.0722 * out[:, :, 0] + 0.7152 * out[:, :, 1] + 0.2126 * out[:, :, 2])[:, :, None]
    desat_w = np.clip((out_luma - 0.42) / 0.55, 0.0, 0.42)
    out = out * (1.0 - desat_w) + out_luma * desat_w
    return np.clip(out, 0.0, 1.0)


def rescue_single_bgr(
    bgr: np.ndarray,
    params: dict,
    crop_norm: tuple[float, float, float, float] | None = None,
    spot_darkens: list[tuple[float, float, float, float, float, float]] | None = None,
    seed: int = 42,
) -> np.ndarray:
    """執行單次原檔救援流程，回傳處理後 BGR uint8。"""
    work = bgr

    # 1. 構圖裁切（優先在最前面完成，減少後續計算與避免邊角燈光干擾）
    if crop_norm is not None:
        h, w = work.shape[:2]
        x0 = max(0, min(w - 2, int(round(w * crop_norm[0]))))
        y0 = max(0, min(h - 2, int(round(h * crop_norm[1]))))
        x1 = max(x0 + 2, min(w, int(round(w * crop_norm[2]))))
        y1 = max(y0 + 2, min(h, int(round(h * crop_norm[3]))))
        work = work[y0:y1, x0:x1].copy()

    # 2. 降噪（高 ISO 用 NLM；微光暗照用 LAB prelift bilateral）
    nlm_h = float(params.get("nlm_h", 0.0))
    nlm_color = float(params.get("nlm_color", 0.0))
    if nlm_h > 0.0 or nlm_color > 0.0:
        work = cv2.fastNlMeansDenoisingColored(
            work,
            None,
            h=max(0.5, nlm_h),
            hColor=max(0.5, nlm_color if nlm_color > 0 else nlm_h * 1.8),
            templateWindowSize=7,
            searchWindowSize=21,
        )
    else:
        work = prelift_denoise(
            work,
            chroma_d=int(params.get("chroma_d", 9)),
            chroma_sigma=float(params.get("chroma_sigma", 36.0)),
            luma_sigma=float(params.get("luma_sigma", 12.0)),
        )

    # 3. 選用：調和現場藍紫 LED 背景溢色（例如石牆／舞台藍黃混光）
    blue_spill = float(params.get("remove_blue_spill", 0.0))
    if blue_spill > 0.01:
        hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV).astype(np.float32)
        H, S = hsv[:, :, 0], hsv[:, :, 1]
        blue_purp = np.clip(1.0 - np.abs(H - 125.0) / 30.0, 0.0, 1.0)
        hsv[:, :, 1] = np.clip(S * (1.0 - np.clip(blue_spill, 0.0, 1.0) * blue_purp), 0.0, 255.0)
        work = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    # 4. 真線性光 Kelvin 白平衡（保護過亮燭火核心不轉青）
    lin = srgb_to_linear(work.astype(np.float32) / 255.0)
    wb_bgr = params.get("wb_linear_bgr", [1.0, 1.0, 1.0])
    wb = np.array(wb_bgr, dtype=np.float32).reshape((1, 1, 3))
    lin_luma = 0.0722 * lin[:, :, 0] + 0.7152 * lin[:, :, 1] + 0.2126 * lin[:, :, 2]
    flame_protect = np.clip((lin_luma - 0.55) / 0.35, 0.0, 1.0)[:, :, None]
    eff_wb = wb * (1.0 - flame_protect) + 1.0 * flame_protect
    lin = lin * eff_wb

    # 5. 線性光 Filmic 曝光與柔肩壓縮
    lin_tm = filmic_tonemap_linear(
        lin,
        exposure_ev=float(params.get("exposure_ev", 0.0)),
        white_point=float(params.get("white_point", 3.0)),
        shadow_toe=float(params.get("shadow_toe", 0.0008)),
        shoulder_strength=float(params.get("shoulder_strength", 1.0)),
    )
    img = linear_to_srgb(lin_tm)

    # 6. 輕微黑階錨定、中調 Gamma 與柔和高光天花板
    black_point = float(params.get("black_point", 0.0))
    if black_point > 0:
        img = np.clip((img - black_point) / max(1e-4, 1.0 - black_point), 0.0, 1.0)
    gamma_mid = float(params.get("gamma_mid", 1.0))
    if abs(gamma_mid - 1.0) > 1e-3:
        img = np.power(np.clip(img, 0.0, 1.0), gamma_mid)
    hi_ceil = float(params.get("highlight_ceiling", 0.94))
    if hi_ceil < 0.999:
        over = np.maximum(img - 0.72, 0.0)
        headroom = max(0.05, hi_ceil - 0.72)
        img = np.where(img > 0.72, 0.72 + headroom * (over / (over + headroom * 0.85)), img)

    # 7. 局部平滑壓暗遮罩（例如壓暗角落天花板強燈或略亮臉龐）
    if spot_darkens:
        ch, cw = img.shape[:2]
        yy = (np.arange(ch, dtype=np.float32) / max(1.0, float(ch)))[:, None]
        xx = (np.arange(cw, dtype=np.float32) / max(1.0, float(cw)))[None, :]
        for cx, cy, rx, ry, amount, luma_gate in spot_darkens:
            mask_zone = np.exp(-0.5 * (((xx - cx) / max(1e-3, rx)) ** 2 + ((yy - cy) / max(1e-3, ry)) ** 2)).astype(np.float32)
            if luma_gate > 0.0:
                luma_s = 0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]
                gate = np.clip((luma_s - luma_gate) / max(0.1, 0.80 - luma_gate), 0.0, 1.0)
                mask_zone = mask_zone * gate
            img = np.clip(img * (1.0 - float(np.clip(amount, 0.0, 0.85)) * mask_zone[:, :, None]), 0.0, 1.0)

    # 8. 精細 LAB 潤色與冷藍補暖
    u8 = (np.clip(img, 0.0, 1.0) * 255.0).astype(np.uint8)
    lab_a_fine = float(params.get("lab_a_fine", 0.0))
    lab_b_fine = float(params.get("lab_b_fine", 0.0))
    if abs(lab_a_fine) > 0.05 or abs(lab_b_fine) > 0.05 or blue_spill > 0.01:
        lab = cv2.cvtColor(u8, cv2.COLOR_BGR2LAB).astype(np.float32)
        L, A, B = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]
        w_l = np.power(np.clip(np.sin(np.clip(L / 255.0, 0.0, 1.0) * np.pi), 0.0, 1.0), 0.6)
        if blue_spill > 0.01:
            cool_patch = np.clip((127.0 - B) / 18.0, 0.0, 1.0)
            B = B + cool_patch * (8.0 * blue_spill)
        lab[:, :, 1] = np.clip(A + lab_a_fine * w_l, 0.0, 255.0)
        lab[:, :, 2] = np.clip(B + lab_b_fine * w_l, 0.0, 255.0)
        u8 = cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2BGR)

    # 9. 選擇性抑制過飽和黃橘色 / 舞台紫紅溢色
    yellow_tame = float(params.get("yellow_sat_tame", 1.0))
    global_sat = float(params.get("global_sat", 1.0))
    purple_tame = float(params.get("purple_tame", 0.0))
    if abs(yellow_tame - 1.0) > 0.01 or abs(global_sat - 1.0) > 0.01 or purple_tame > 0.01:
        hsv = cv2.cvtColor(u8, cv2.COLOR_BGR2HSV).astype(np.float32)
        H, S = hsv[:, :, 0], hsv[:, :, 1]
        yel_mask = np.clip(1.0 - np.abs(H - 23.0) / 13.0, 0.0, 1.0)
        sat_mult = global_sat * (1.0 - (1.0 - yellow_tame) * yel_mask)
        if purple_tame > 0.01:
            # OpenCV 紫紅／洋紅約 H 130..172
            purp_mask = np.clip(1.0 - np.abs(H - 150.0) / 22.0, 0.0, 1.0)
            sat_mult = sat_mult * (1.0 - np.clip(purple_tame, 0.0, 0.9) * purp_mask)
        hsv[:, :, 1] = np.clip(S * sat_mult, 0.0, 255.0)
        u8 = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    img = u8.astype(np.float32) / 255.0

    # 10. 極輕微冷靜暗部錨定與自然邊角暗角
    sh_c = np.array(params.get("shadow_cool_bgr", [0.0, 0.0, 0.0]), dtype=np.float32).reshape((1, 1, 3))
    if np.any(sh_c != 0):
        luma = 0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]
        sh_w = (np.power(np.clip(1.0 - luma, 0.0, 1.0), 2.8) * np.clip(luma / 0.035, 0.0, 1.0))[:, :, None]
        img = np.clip(img + sh_w * sh_c, 0.0, 1.0)

    vignette = float(params.get("vignette", 0.0))
    if vignette > 0.01:
        h, w = img.shape[:2]
        ny = ((np.arange(h, dtype=np.float32) - h / 2.0) / max(1.0, h / 2.0))[:, None]
        nx = ((np.arange(w, dtype=np.float32) - w / 2.0) / max(1.0, w / 2.0))[None, :]
        r2 = nx * nx + ny * ny
        vig_m = np.clip(1.0 - vignette * np.clip((r2 - 0.42) / 1.45, 0.0, 1.0), 0.65, 1.0)
        img *= vig_m[:, :, None]

    grain = float(params.get("grain", 0.0))
    if grain > 0.001:
        rng = np.random.default_rng(seed)
        h, w = img.shape[:2]
        luma = 0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]
        noise = rng.standard_normal(size=(h, w), dtype=np.float32) * grain
        mid_w = np.clip(1.0 - np.abs(luma - 0.30) * 1.5, 0.15, 1.0)
        img = np.clip(img + (noise * mid_w)[:, :, None], 0.0, 1.0)

    out_u8 = (np.clip(img, 0.0, 1.0) * 255.0).astype(np.uint8)

    # 11. Sobel 邊緣門控微銳化（只銳化眼睛、睫毛、織物輪廓，絕不銳化平滑膚色與暗部雜訊）
    edge_sharpen = float(params.get("edge_sharpen", 0.20))
    if edge_sharpen > 0.01:
        gray = cv2.cvtColor(out_u8, cv2.COLOR_BGR2GRAY).astype(np.float32)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        edge_mag = np.sqrt(gx * gx + gy * gy)
        edge_mask = np.clip((edge_mag - 18.0) / 45.0, 0.0, 1.0)
        luma_gate = np.clip((gray - 24.0) / 40.0, 0.0, 1.0)
        gate = (edge_mask * luma_gate)[:, :, None]
        blur = cv2.GaussianBlur(out_u8, (0, 0), 1.1)
        detail = out_u8.astype(np.float32) - blur.astype(np.float32)
        out_u8 = np.clip(out_u8.astype(np.float32) + detail * edge_sharpen * gate, 0, 255).astype(np.uint8)

    return out_u8


def audit_rescued_bgr(bgr: np.ndarray) -> dict:
    """量化檢查救援成品：曝光中位數、高光爆色比例（R/G>=250）與 LAB 色偏。"""
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    p50, p95, p99 = [int(x) for x in np.percentile(gray, [50, 95, 99])]
    r_clip = float((bgr[:, :, 2] >= 250).mean() * 100.0)
    g_clip = float((bgr[:, :, 1] >= 250).mean() * 100.0)
    p99_rgb = [int(np.percentile(bgr[:, :, c], 99)) for c in (2, 1, 0)]
    small = cv2.resize(bgr, (640, max(2, int(640 * h / max(1, w)))), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
    m = lab[:, :, 0] >= 25.0
    la = float(lab[:, :, 1][m].mean() - 128.0) if np.any(m) else 0.0
    lb = float(lab[:, :, 2][m].mean() - 128.0) if np.any(m) else 0.0

    warnings = []
    if r_clip >= 1.5 or g_clip >= 1.5:
        warnings.append(f"高光仍有輕微過曝（R>=250: {r_clip:.2f}%, G>=250: {g_clip:.2f}%），建議降低 --ev 或提高 --shoulder")
    if lb >= 16.0:
        warnings.append(f"畫面可能偏黃（LAB b={lb:+.1f}），建議調高 --wb-bgr 的 B 通道並調低 R 通道")
    return {
        "width": int(w),
        "height": int(h),
        "mean_luma": round(float(gray.mean()), 1),
        "p50": p50,
        "p95": p95,
        "p99": p99,
        "r_clip_pct": round(r_clip, 2),
        "g_clip_pct": round(g_clip, 2),
        "p99_rgb": p99_rgb,
        "lab_a": round(la, 1),
        "lab_b": round(lb, 1),
        "warnings": warnings,
    }


def save_rescue_comparison(before: np.ndarray, after: np.ndarray, dst: Path, title: str) -> None:
    tw = 700
    bh, bw = before.shape[:2]
    ah, aw = after.shape[:2]
    b_s = cv2.resize(before, (tw, max(2, int(bh * tw / max(1, bw)))), interpolation=cv2.INTER_AREA)
    a_s = cv2.resize(after, (tw, max(2, int(ah * tw / max(1, aw)))), interpolation=cv2.INTER_AREA)
    max_h = max(b_s.shape[0], a_s.shape[0])
    canvas = np.full((max_h + 34, tw * 2, 3), 18, dtype=np.uint8)
    canvas[34 : 34 + b_s.shape[0], 0:tw] = b_s
    canvas[34 : 34 + a_s.shape[0], tw : tw * 2] = a_s
    cv2.putText(canvas, title[:95], (12, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (235, 245, 255), 1, cv2.LINE_AA)
    save_photo(canvas, dst, quality=90)


def resolve_raw_file(raw_dir: Path, name_or_rel: str) -> Path | None:
    cand = raw_dir / name_or_rel
    if cand.exists():
        return cand
    norm = name_or_rel.replace("\\", "/").lstrip("./")
    if norm.startswith("01_raw/"):
        cand2 = raw_dir / norm[len("01_raw/"):]
        if cand2.exists():
            return cand2
    target_lower = Path(norm).name.lower()
    for p in raw_dir.rglob("*"):
        if p.is_file() and p.name.lower() == target_lower:
            return p
    return None


def sync_rescued_to_qc(proj_root: Path, raw_abs: Path, rescued_abs: Path, preset_name: str) -> None:
    """將救援成品同步至 02_qc/fixed/，移出 _soft_deleted/，並更新 qc_manifest.json 與 qc_report.md。"""
    raw_dir = proj_root / "01_raw"
    rel_inside = raw_abs.relative_to(raw_dir)
    raw_rel = (Path("01_raw") / rel_inside).as_posix()

    fixed_dst = proj_root / "02_qc" / "fixed" / rel_inside
    fixed_dst.parent.mkdir(parents=True, exist_ok=True)
    fixed_dst.write_bytes(rescued_abs.read_bytes())

    old_soft = proj_root / "02_qc" / "_soft_deleted" / rel_inside
    for p in (old_soft, old_soft.with_suffix(old_soft.suffix + ".pointer.txt")):
        if p.exists() or p.is_symlink():
            p.unlink()

    manifest_path = proj_root / "02_qc" / "qc_manifest.json"
    if not manifest_path.exists():
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for it in manifest.get("items", []):
        if it.get("raw_rel") == raw_rel:
            it["status"] = "FIXED"
            it["active_rel"] = (Path("02_qc/fixed") / rel_inside).as_posix()
            it["link_kind"] = "rescued_custom"
            it["rescuable_lowlight"] = False
            msg = f"單次原檔客製救援完成（{preset_name}）"
            if msg not in it["reasons"]:
                it["reasons"].append(msg)
            break

    items = manifest["items"]
    manifest["summary"] = {
        "total": len(items),
        "pass": sum(1 for x in items if x["status"] == "PASS"),
        "fixed": sum(1 for x in items if x["status"] == "FIXED"),
        "soft_deleted": sum(1 for x in items if x["status"] == "SOFT_DELETED"),
        "rescuable_lowlight": sum(1 for x in items if x.get("status") == "SOFT_DELETED" and x.get("rescuable_lowlight")),
    }
    manifest["updated_at"] = datetime.now().astimezone().isoformat()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(proj_root, manifest)


def revert_to_soft_delete(proj_root: Path, filenames: list[str]) -> int:
    """將救援效果不理想的照片乾淨退回 02_qc/_soft_deleted/（原檔 01_raw/ 永不動）。"""
    raw_dir = proj_root / "01_raw"
    manifest_path = proj_root / "02_qc" / "qc_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
    reverted = 0

    for name in filenames:
        raw_abs = resolve_raw_file(raw_dir, name)
        if raw_abs is None:
            print(f"找不到原檔：{name}")
            continue
        rel_inside = raw_abs.relative_to(raw_dir)
        raw_rel = (Path("01_raw") / rel_inside).as_posix()

        for folder in ("rescued_custom", "fixed", "pass"):
            cand = proj_root / "02_qc" / folder / rel_inside
            for p in (cand, cand.with_suffix(cand.suffix + ".pointer.txt")):
                if p.exists() or p.is_symlink():
                    p.unlink()

        soft_dst = proj_root / "02_qc" / "_soft_deleted" / rel_inside
        link_kind = safe_link_or_pointer(raw_abs, soft_dst)
        reverted += 1
        print(f"已退回軟刪除：{raw_rel} → 02_qc/_soft_deleted/{rel_inside.as_posix()} ({link_kind})")

        if manifest is not None:
            for it in manifest.get("items", []):
                if it.get("raw_rel") == raw_rel:
                    it["status"] = "SOFT_DELETED"
                    it["active_rel"] = (Path("02_qc/_soft_deleted") / rel_inside).as_posix()
                    it["link_kind"] = link_kind
                    it["rescuable_lowlight"] = False
                    if "救援評估未達標，退回軟刪除" not in it["reasons"]:
                        it["reasons"].append("救援評估未達標，退回軟刪除")
                    break

    if manifest is not None and reverted > 0:
        items = manifest["items"]
        manifest["summary"] = {
            "total": len(items),
            "pass": sum(1 for x in items if x["status"] == "PASS"),
            "fixed": sum(1 for x in items if x["status"] == "FIXED"),
            "soft_deleted": sum(1 for x in items if x["status"] == "SOFT_DELETED"),
            "rescuable_lowlight": sum(1 for x in items if x.get("status") == "SOFT_DELETED" and x.get("rescuable_lowlight")),
        }
        manifest["updated_at"] = datetime.now().astimezone().isoformat()
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        write_report(proj_root, manifest)
    return 0


def parse_crop(spec: str | None) -> tuple[float, float, float, float] | None:
    if not spec:
        return None
    parts = [float(x.strip()) for x in spec.split(",")]
    if len(parts) != 4:
        raise ValueError("--crop 必須為 4 個 0..1 比例值：x0,y0,x1,y1")
    return parts[0], parts[1], parts[2], parts[3]


def parse_spot_darkens(specs: list[str] | None) -> list[tuple[float, float, float, float, float, float]]:
    out = []
    for s in specs or []:
        parts = [float(x.strip()) for x in s.split(",")]
        if len(parts) == 5:
            out.append((parts[0], parts[1], parts[2], parts[3], parts[4], 0.0))
        elif len(parts) == 6:
            out.append((parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]))
        else:
            raise ValueError("--spot-darken 格式必須為 cx,cy,rx,ry,amount[,luma_gate]")
    return out


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="客製照片單次原檔救援引擎（真線性光白平衡＋Filmic 高光壓縮＋NLM 降噪）")
    parser.add_argument("--list-presets", action="store_true", help="列出所有內建救援預設")
    parser.add_argument("--project", help="專案名稱（從 01_raw/ 唯讀讀取原檔）")
    parser.add_argument("--files", nargs="+", help="欲救援的檔名或相對路徑（搭配 --project）")
    parser.add_argument("--out-dir", help="自訂輸出資料夾（預設 projects/<專案>/02_qc/rescued_custom/）")
    parser.add_argument("--input", help="單張原始照片路徑（單檔模式）")
    parser.add_argument("--out", help="單張輸出路徑（單檔模式）")
    parser.add_argument("--preset", default="candlelight_rescue", help="救援預設名稱（預設 candlelight_rescue）")

    # 精細微調參數（皆為選填，覆寫 preset 對應項目）
    parser.add_argument("--wb-bgr", help="線性光白平衡乘數 B,G,R（例：1.95,1.03,0.78）")
    parser.add_argument("--ev", type=float, default=None, help="線性光曝光補償 EV（例：1.65）")
    parser.add_argument("--white-point", type=float, default=None, help="Filmic 白點（預設依 preset）")
    parser.add_argument("--shoulder", type=float, default=None, help="Filmic 高光柔肩強度（越大越防過曝）")
    parser.add_argument("--ceiling", type=float, default=None, help="高光天花板 0.80~0.99")
    parser.add_argument("--gamma", type=float, default=None, help="中調 Gamma（>1 略壓暗，<1 略提亮）")
    parser.add_argument("--nlm-h", type=float, default=None, help="高 ISO NLM 亮度降噪強度（例：5.5）")
    parser.add_argument("--nlm-color", type=float, default=None, help="高 ISO NLM 色彩降噪強度（例：10.5）")
    parser.add_argument("--lab-a", type=float, default=None, help="LAB a 微調（負值去洋紅、正值增紅潤）")
    parser.add_argument("--lab-b", type=float, default=None, help="LAB b 微調（負值去黃、正值增暖）")
    parser.add_argument("--yellow-tame", type=float, default=None, help="黃橘色飽和抑制倍率（例：0.75）")
    parser.add_argument("--purple-tame", type=float, default=None, help="舞台紫紅 LED 溢色抑制強度 0~0.9")
    parser.add_argument("--remove-blue-spill", type=float, default=None, help="背景藍紫 LED 溢色抑制強度 0~1.0")
    parser.add_argument("--vignette", type=float, default=None, help="自然邊緣暗角強度 0~0.4")
    parser.add_argument("--edge-sharpen", type=float, default=None, help="Sobel 邊緣門控銳化強度 0~0.5")
    parser.add_argument("--crop", help="裁切比例 x0,y0,x1,y1（0..1，例：0.165,0.195,0.970,1.0）")
    parser.add_argument(
        "--spot-darken",
        action="append",
        help="局部高斯壓暗 cx,cy,rx,ry,amount[,luma_gate]（可重複指定多處）",
    )

    parser.add_argument("--sync-qc", action="store_true", help="救援後同步更新 02_qc/fixed/ 與 qc_manifest.json")
    parser.add_argument("--revert-soft-delete", nargs="+", help="將指定救援不佳的照片退回 02_qc/_soft_deleted/")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    ws = Path(args.workspace)
    presets = load_rescue_presets(ws)

    if args.list_presets:
        print("=== 可用的照片單次原檔救援預設 ===")
        for k, v in presets.items():
            print(f"  - {k:<20} | {v.get('label', k)}")
            print(f"    {v.get('summary', '')}")
        return 0

    if args.revert_soft_delete:
        if not args.project:
            print("請搭配 --project <專案名> 使用 --revert-soft-delete。")
            return 1
        proj_root = create_project(args.project, ws)
        return revert_to_soft_delete(proj_root, args.revert_soft_delete)

    if args.preset not in presets:
        print(f"找不到救援預設：{args.preset}（可用：{', '.join(presets.keys())}）")
        return 1

    params = dict(presets[args.preset])
    if args.wb_bgr:
        wb_parts = [float(x.strip()) for x in args.wb_bgr.split(",")]
        if len(wb_parts) != 3:
            print("--wb-bgr 必須為 3 個數字：B,G,R")
            return 1
        params["wb_linear_bgr"] = wb_parts
    override_map = {
        "exposure_ev": args.ev,
        "white_point": args.white_point,
        "shoulder_strength": args.shoulder,
        "highlight_ceiling": args.ceiling,
        "gamma_mid": args.gamma,
        "nlm_h": args.nlm_h,
        "nlm_color": args.nlm_color,
        "lab_a_fine": args.lab_a,
        "lab_b_fine": args.lab_b,
        "yellow_sat_tame": args.yellow_tame,
        "purple_tame": args.purple_tame,
        "remove_blue_spill": args.remove_blue_spill,
        "vignette": args.vignette,
        "edge_sharpen": args.edge_sharpen,
    }
    for k, val in override_map.items():
        if val is not None:
            params[k] = val

    crop_norm = parse_crop(args.crop)
    spot_darkens = parse_spot_darkens(args.spot_darken)

    # 單檔模式
    if args.input:
        src = Path(args.input).expanduser().resolve()
        if not src.exists():
            print(f"找不到輸入照片：{src}")
            return 1
        dst = Path(args.out).expanduser().resolve() if args.out else src.with_name(f"{src.stem}_rescued.jpg")
        t0 = time.perf_counter()
        bgr, _ = load_photo_exif_upright(src)
        if bgr is None:
            print(f"無法讀取照片：{src}")
            return 1
        out = rescue_single_bgr(bgr, params, crop_norm=crop_norm, spot_darkens=spot_darkens)
        save_photo(out, dst, quality=96, subsampling_444=True)
        cmp_path = dst.with_name(f"{dst.stem}_compare.jpg")
        save_rescue_comparison(bgr, out, cmp_path, f"BEFORE (RAW) | AFTER ({args.preset}): {src.name}")
        audit = audit_rescued_bgr(out)
        print(
            f"救援完成（{time.perf_counter()-t0:.1f}s）：{dst} ({audit['width']}x{audit['height']})\n"
            f"  對比縮圖：{cmp_path}\n"
            f"  量化健檢：mean={audit['mean_luma']} p50={audit['p50']} p95={audit['p95']} p99={audit['p99']} | "
            f"R>=250:{audit['r_clip_pct']:.2f}% G>=250:{audit['g_clip_pct']:.2f}% | "
            f"p99 RGB={audit['p99_rgb']} | LAB a={audit['lab_a']:+.1f} b={audit['lab_b']:+.1f}"
        )
        for w_msg in audit["warnings"]:
            print(f"  [注意] {w_msg}")
        return 0

    if not args.project or not args.files:
        print("【使用提醒】請指定 --project <專案名> --files <檔名...> 或使用單檔模式 --input <路徑> --out <路徑>。")
        return 1

    proj_root = create_project(args.project, ws)
    raw_dir = proj_root / "01_raw"
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (proj_root / "02_qc" / "rescued_custom")
    out_dir.mkdir(parents=True, exist_ok=True)
    prev_dir = proj_root / "02_qc" / "_previews" if not args.out_dir else (out_dir / "_previews")
    prev_dir.mkdir(parents=True, exist_ok=True)

    print(f"開始單次原檔救援（預設：{args.preset}，共 {len(args.files)} 張，01_raw/ 唯讀保護）...")
    for idx, fname in enumerate(args.files, 1):
        t0 = time.perf_counter()
        raw_abs = resolve_raw_file(raw_dir, fname)
        if raw_abs is None:
            print(f"  [{idx}/{len(args.files)}] 找不到原檔：{fname}")
            continue
        bgr, _ = load_photo_exif_upright(raw_abs)
        if bgr is None:
            print(f"  [{idx}/{len(args.files)}] 無法解碼：{raw_abs}")
            continue
        out = rescue_single_bgr(bgr, params, crop_norm=crop_norm, spot_darkens=spot_darkens, seed=1000 + idx)
        dst = out_dir / raw_abs.name
        save_photo(out, dst, quality=96, subsampling_444=True)
        cmp_path = prev_dir / f"rescue_{raw_abs.stem}.jpg"
        save_rescue_comparison(bgr, out, cmp_path, f"BEFORE (01_raw) | AFTER ({args.preset}): {raw_abs.name}")

        if args.sync_qc and not args.out_dir:
            sync_rescued_to_qc(proj_root, raw_abs, dst, args.preset)

        audit = audit_rescued_bgr(out)
        print(
            f"  [{idx}/{len(args.files)}] {raw_abs.name} ({time.perf_counter()-t0:.1f}s) → {dst.name} | "
            f"mean={audit['mean_luma']} R>=250:{audit['r_clip_pct']:.2f}% G>=250:{audit['g_clip_pct']:.2f}% | "
            f"LAB a={audit['lab_a']:+.1f} b={audit['lab_b']:+.1f}"
        )
        for w_msg in audit["warnings"]:
            print(f"      [注意] {w_msg}")

    print(f"\n完成！救援成品資料夾：{out_dir}")
    print(f"前後對比縮圖：{prev_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
