import glob
import os
import re
import unicodedata
from datetime import datetime

import pandas as pd
import requests

_CN_DIGITS = {
    '零': 0, '一': 1, '二': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
}


def _parse_cn_int(text: str):
    """Parse Chinese integers from 0 to 99 (e.g. '十' -> 10, '三十六' -> 36)."""
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == '十':
        return 10
    if '十' in text:
        parts = text.split('十')
        if len(parts) != 2:
            return None
        tens = 1 if parts[0] == '' else _CN_DIGITS.get(parts[0])
        ones = 0 if parts[1] == '' else _CN_DIGITS.get(parts[1])
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(text) == 1 and text in _CN_DIGITS:
        return _CN_DIGITS[text]
    return None


def cn_floor_to_num(s) -> str:
    """Convert Chinese floor names (e.g. '十層' -> '10', '三十六層' -> '36', '地下一層' -> '-1')."""
    if pd.isna(s):
        return '—'
    if isinstance(s, (int, float)):
        return str(int(s)) if float(s).is_integer() else str(s)
    text = normalize_text(s)
    if not text:
        return '—'
    core = text[:-1].strip() if text.endswith('層') else text
    if core.startswith('地下'):
        num = _parse_cn_int(core[2:])
        return f"-{num}" if num is not None else text
    num = _parse_cn_int(core)
    return str(num) if num is not None else text


def normalize_text(s) -> str:
    """Normalize full-width/half-width characters (NFKC) and trim whitespace."""
    if pd.isna(s):
        return ''
    return unicodedata.normalize('NFKC', str(s)).strip()


def format_roc_date(val) -> str:
    """Format ROC date string: 1150222 -> 115-02-22."""
    if pd.isna(val):
        return '—'
    raw = str(int(val)) if isinstance(val, float) and val.is_integer() else str(val).strip()
    if len(raw) == 7 and raw.isdigit():
        return f"{raw[:3]}-{raw[3:5]}-{raw[5:7]}"
    return raw or '—'


# Mapping of target source filenames to filter config.
# filter_col: the DataFrame column to filter on
# filter_values: list of values; uses isin() for "鄉鎮市區", normalized str.contains() for others
TARGET_FILES = {
    "k_lvr_land_b.xls": {
        "filter_col": "鄉鎮市區",
        "filter_values": ["頭份市", "竹南鎮"],        # 苗栗縣 頭份,竹南
    },
    "e_lvr_land_b.xls": {
        "filter_col": "鄉鎮市區",
        "filter_values": ["苓雅區", "前鎮區", "新興區", "三民區", "大寮區"],  # 高雄市
    },
    "e_lvr_land_a.xls": {
        "filter_col": "土地位置建物門牌",
        "filter_values": ["高雄市苓雅區七賢一路67號"],
    },
}


def transform_dataframe(df: pd.DataFrame, config: dict) -> tuple[pd.DataFrame, dict]:
    """Filter, clean, compute metrics, sort, and build summary statistics for a PLVR DataFrame."""
    filter_col = config["filter_col"]
    filter_values = config["filter_values"]

    # Drop row 0 if it is the English header row provided by PLVR
    if len(df) > 0 and isinstance(df.iloc[0, 0], str) and "villages" in df.iloc[0, 0].lower():
        df = df.iloc[1:].copy()
    else:
        df = df.copy()

    # Apply filter (with NFKC normalization for non-district text columns like addresses)
    if filter_col not in df.columns:
        df = df.iloc[0:0].copy()
    elif filter_col == "鄉鎮市區":
        normalized_targets = [normalize_text(v) for v in filter_values]
        df = df[df[filter_col].map(normalize_text).isin(normalized_targets)].copy()
    else:
        normalized_targets = [normalize_text(v) for v in filter_values]
        pattern = '|'.join(map(re.escape, normalized_targets))
        df = df[df[filter_col].map(normalize_text).str.contains(pattern, na=False)].copy()

    # Retain only the required columns (prepend filter_col if not already included)
    cols = [
        '鄉鎮市區', '都市土地使用分區', '交易年月日', '移轉層次', '總樓層數',
        '建物型態', '主要用途', '建物現況格局-房', '建物現況格局-廳',
        '建物現況格局-衛', '建物現況格局-隔間', '總價元', '單價元平方公尺',
        '建物移轉總面積平方公尺', '車位類別', '車位移轉總面積平方公尺', '車位總價元',
        '建案名稱', '棟及號', '備註'
    ]
    if filter_col not in cols:
        cols = [filter_col] + cols
    cols = [c for c in cols if c in df.columns]
    df = df[cols].copy()

    if df.empty:
        summary = {
            "total_count": 0,
            "date_min": None,
            "date_max": None,
            "price_metric": "不含車位單價萬坪",
            "unit_price_median": None,
            "unit_price_min": None,
            "unit_price_max": None,
            "district_counts": {},
        }
        return df, summary

    # Convert numeric fields safely
    for num_col in ['建物移轉總面積平方公尺', '車位移轉總面積平方公尺', '車位總價元', '總價元']:
        if num_col in df.columns:
            df[num_col] = pd.to_numeric(df[num_col], errors='coerce')

    # Calculate area in ping (1 sqm = 0.3025 ping)
    df['含車位坪數'] = (df['建物移轉總面積平方公尺'] * 0.3025).round(2)
    df['車位坪數'] = (df['車位移轉總面積平方公尺'].fillna(0) * 0.3025).round(2)
    df['不含車位坪數'] = (df['含車位坪數'] - df['車位坪數']).round(2)

    # Convert floor names to Arabic numbers
    if '移轉層次' in df.columns:
        df['移轉層次'] = df['移轉層次'].apply(cn_floor_to_num)
    if '總樓層數' in df.columns:
        df['總樓層數'] = df['總樓層數'].apply(cn_floor_to_num)

    # Calculate price per ping (萬/坪), rounded to 1 decimal
    total_area = df['含車位坪數'].where(df['含車位坪數'] > 0)
    df['含車位單價萬坪'] = (df['總價元'] / 10000 / total_area).round(1)

    has_parking_area = df['車位坪數'] > 0
    has_parking_price = df['車位總價元'].fillna(0) > 0
    unsplit_parking = has_parking_area & (~has_parking_price)

    net_price = df['總價元'] - df['車位總價元'].fillna(0)
    net_area = df['不含車位坪數'].where(df['不含車位坪數'] > 0)
    df['不含車位單價萬坪'] = (net_price / 10000 / net_area).round(1)
    # Do not fabricate net unit price when parking area is present but parking price is not split
    df.loc[unsplit_parking, '不含車位單價萬坪'] = float('nan')

    # Sort by transaction date descending, then district and project name ascending
    df['_sort_date'] = pd.to_numeric(df['交易年月日'], errors='coerce').fillna(0)
    sort_cols = ['_sort_date']
    sort_asc = [False]
    if '鄉鎮市區' in df.columns:
        sort_cols.append('鄉鎮市區')
        sort_asc.append(True)
    if '建案名稱' in df.columns:
        sort_cols.append('建案名稱')
        sort_asc.append(True)
    df = df.sort_values(by=sort_cols, ascending=sort_asc, na_position='last').drop(columns=['_sort_date']).reset_index(drop=True)

    # Build summary statistics
    valid_dates = pd.to_numeric(df['交易年月日'], errors='coerce').dropna()
    date_min = format_roc_date(int(valid_dates.min())) if not valid_dates.empty else None
    date_max = format_roc_date(int(valid_dates.max())) if not valid_dates.empty else None

    if df['不含車位單價萬坪'].notna().any():
        price_metric = '不含車位單價萬坪'
        valid_prices = df['不含車位單價萬坪'].dropna()
    else:
        price_metric = '含車位單價萬坪'
        valid_prices = df['含車位單價萬坪'].dropna()

    summary = {
        "total_count": len(df),
        "date_min": date_min,
        "date_max": date_max,
        "price_metric": price_metric,
        "unit_price_median": round(float(valid_prices.median()), 1) if not valid_prices.empty else None,
        "unit_price_min": round(float(valid_prices.min()), 1) if not valid_prices.empty else None,
        "unit_price_max": round(float(valid_prices.max()), 1) if not valid_prices.empty else None,
        "district_counts": df['鄉鎮市區'].value_counts().to_dict() if '鄉鎮市區' in df.columns else {},
    }

    return df, summary


def process_data(offline: bool = False, save_excel: bool = True):
    current_date = datetime.now().strftime("%Y%m%d")
    os.makedirs("input", exist_ok=True)
    if save_excel:
        os.makedirs("output", exist_ok=True)

    results = []

    for file_name, config in TARGET_FILES.items():
        output_file_key = file_name.replace('.xls', '')
        download_url = f"https://plvr.land.moi.gov.tw/Download?fileName={file_name}"
        input_path = f"input/{output_file_key}_{current_date}.xls"

        try:
            if offline:
                candidates = sorted(glob.glob(f"input/{output_file_key}_*.xls"), reverse=True)
                if not candidates:
                    print(f"⚠️ No local input file found for {file_name}, skipping.")
                    continue
                input_path = candidates[0]
                print(f"📂 [Offline] Reading {input_path} ...")
            else:
                print(f"📥 Downloading {file_name} ...")
                resp = requests.get(download_url, timeout=30)
                resp.raise_for_status()
                with open(input_path, "wb") as f:
                    f.write(resp.content)
            raw_df = pd.read_excel(input_path)
            df, summary = transform_dataframe(raw_df, config)
        except Exception as e:
            print(f"❌ Failed to download or process {file_name}: {e}")
            continue

        output_path = None
        if not df.empty and save_excel:
            output_path = f"output/filtered_data_{output_file_key}_{current_date}.xlsx"
            df.to_excel(output_path, index=False, engine='openpyxl')

        records = df.to_dict(orient='records')
        results.append((output_file_key, records, output_path, config, summary))

    return results
