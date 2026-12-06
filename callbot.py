import argparse
import math
import os

import discord
from discord.ext import commands
from dotenv import load_dotenv

from process_data import format_roc_date, process_data

# Load environment variables from .env file
load_dotenv(override=True)

# Mapping file key to region display name
REGION_NAMES = {
    "k_lvr_land_b": "苗栗縣",
    "e_lvr_land_b": "高雄市",
    "e_lvr_land_a": "高雄市",
}

MAX_DISCORD_RECORDS = None  # None = paginate all records without truncation
MAX_FIELDS_PER_EMBED = 25
MAX_EMBED_CHARS = 5500  # Keep 500-char safety margin under Discord's 6,000-char limit
MAX_FIELD_NAME_LEN = 256
MAX_FIELD_VALUE_LEN = 1024


def _is_valid_num(val) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        return not math.isnan(float(val))
    except (TypeError, ValueError):
        return False


def _clean_str(val, default: str = "—") -> str:
    if val is None:
        return default
    if isinstance(val, float) and math.isnan(val):
        return default
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none"):
        return default
    return s


def _fmt_int(val, default: str = "0") -> str:
    if not _is_valid_num(val):
        return default
    return str(int(round(float(val))))


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _build_summary_description(summary: dict) -> str:
    total = summary.get("total_count", 0)
    date_min = summary.get("date_min")
    date_max = summary.get("date_max")
    if date_min and date_max:
        date_str = date_min if date_min == date_max else f"{date_min} ~ {date_max}"
        lines = [f"📊 本期共 **{total}** 筆成交（交易日 {date_str}）"]
    else:
        lines = [f"📊 本期共 **{total}** 筆成交"]

    median = summary.get("unit_price_median")
    p_min = summary.get("unit_price_min")
    p_max = summary.get("unit_price_max")
    metric_label = "不含車位單價" if summary.get("price_metric") == "不含車位單價萬坪" else "含車位單價"
    if median is not None:
        if p_min == p_max:
            lines.append(f"💰 {metric_label}：**{median:.1f}** 萬/坪")
        else:
            lines.append(f"💰 {metric_label}：中位數 **{median:.1f}** 萬/坪（區間 {p_min:.1f} ~ {p_max:.1f} 萬/坪）")

    district_counts = summary.get("district_counts") or {}
    if len(district_counts) > 1:
        dist_str = "、".join(f"{d} {c}筆" for d, c in district_counts.items())
        lines.append(f"📍 各區分布：{dist_str}")

    return "\n".join(lines)


def _format_record_field(idx: int, item: dict, is_presale: bool) -> tuple[str, str]:
    fmt_date = format_roc_date(item.get("交易年月日"))
    district = _clean_str(item.get("鄉鎮市區"))

    total_price = item.get("總價元")
    price_wan_str = f"{round(float(total_price) / 10000)} 萬" if _is_valid_num(total_price) else "—"

    # Parking info
    parking_price = item.get("車位總價元")
    parking_ping = item.get("車位坪數")
    parking_type = _clean_str(item.get("車位類別"), default="")

    has_parking_price = _is_valid_num(parking_price) and float(parking_price) > 0
    has_parking_area = _is_valid_num(parking_ping) and float(parking_ping) > 0

    if has_parking_price:
        parking_wan = round(float(parking_price) / 10000)
        p_label = parking_type or "車位"
        if has_parking_area:
            parking_str = f"{p_label} / {float(parking_ping):.2f}坪 / {parking_wan}萬"
        else:
            parking_str = f"{p_label} / {parking_wan}萬"
    elif has_parking_area or parking_type:
        p_label = parking_type or "車位"
        if has_parking_area:
            parking_str = f"{p_label} / {float(parking_ping):.2f}坪（未拆價）"
        else:
            parking_str = f"{p_label}（未拆價）"
    else:
        parking_str = "無"

    # Field header
    if is_presale:
        project_name = _clean_str(item.get("建案名稱"))
        name = f"{idx}. {project_name} | {district} | {price_wan_str} | {fmt_date}"
    else:
        address = _clean_str(item.get("土地位置建物門牌"))
        name = f"{idx}. {address} | {price_wan_str} | {fmt_date}"

    # Area & unit price lines
    net_area = item.get("不含車位坪數")
    net_unit = item.get("不含車位單價萬坪")
    total_area = item.get("含車位坪數")
    total_unit = item.get("含車位單價萬坪")

    is_pure_parking = _is_valid_num(net_area) and float(net_area) <= 0 and has_parking_area

    lines = []
    if is_pure_parking:
        lines.append("交易類型：純車位交易")
        lines.append(f"車位資訊：{parking_str}")
    else:
        room = _fmt_int(item.get("建物現況格局-房"))
        hall = _fmt_int(item.get("建物現況格局-廳"))
        bath = _fmt_int(item.get("建物現況格局-衛"))
        partition = _clean_str(item.get("建物現況格局-隔間"))
        lines.append(f"格局：{room}房 {hall}廳 {bath}衛／隔間：{partition}")

        if _is_valid_num(net_area):
            if _is_valid_num(net_unit):
                lines.append(f"不含車位：{float(net_area):.2f}坪，{float(net_unit):.1f}萬/坪")
            elif has_parking_area and not has_parking_price:
                lines.append(f"不含車位：{float(net_area):.2f}坪（未拆車位價）")
            else:
                lines.append(f"不含車位：{float(net_area):.2f}坪，—")

        if _is_valid_num(total_area):
            if _is_valid_num(total_unit):
                lines.append(f"含車位：{float(total_area):.2f}坪，{float(total_unit):.1f}萬/坪")
            else:
                lines.append(f"含車位：{float(total_area):.2f}坪，—")

        lines.append(f"車位資訊：{parking_str}")

    floor = _clean_str(item.get("移轉層次"))
    total_floors = _clean_str(item.get("總樓層數"))
    lines.append(f"樓層：{floor}/{total_floors}")

    building_type = _clean_str(item.get("建物型態"))
    lines.append(f"樓型：{building_type}")

    zoning = _clean_str(item.get("都市土地使用分區"), default="")
    if zoning:
        lines.append(f"都市土地使用分區：{zoning}")

    if is_presale:
        unit_no = _clean_str(item.get("棟及號"), default="")
        if unit_no:
            lines.append(f"棟及號：{unit_no}")
    else:
        address = _clean_str(item.get("土地位置建物門牌"), default="")
        if address:
            lines.append(f"門牌：{address}")

    note = _clean_str(item.get("備註"), default="")
    if note:
        lines.append(f"備註：{note}")

    value = "\n".join(lines)
    return _truncate(name, MAX_FIELD_NAME_LEN), _truncate(value, MAX_FIELD_VALUE_LEN)


def build_embeds_for_result(
    file_key: str,
    records: list[dict],
    config: dict,
    summary: dict,
    max_records=MAX_DISCORD_RECORDS,
) -> list[discord.Embed]:
    """Build one or more Discord Embeds respecting 25-field and 6,000-character limits."""
    region = REGION_NAMES.get(file_key, file_key)
    is_presale = file_key.endswith("_b")
    trade_type = "預售屋" if is_presale else "成屋買賣"

    filter_col = config["filter_col"]
    filter_values = config["filter_values"]
    if filter_col == "土地位置建物門牌":
        base_title = f"{region}（{trade_type}）｜門牌：{'、'.join(filter_values)}"
    else:
        base_title = f"{region}（{trade_type}）"

    total_count = summary.get("total_count", len(records))
    if total_count == 0 or not records:
        embed = discord.Embed(
            title=_truncate(base_title, 256),
            description="本期無新成交資料（每月 1、11、21 號更新）",
            color=0x95A5A6,
        )
        return [embed]

    display_records = records[:max_records] if max_records is not None else records
    summary_desc = _build_summary_description(summary)

    # Reserve space for pagination suffix e.g. " (10/10)" and footer
    footer_text = (
        f"顯示最新 {len(display_records)} / 共 {total_count} 筆｜完整明細請見下方 Excel 檔案"
        if total_count > len(display_records)
        else f"共 {total_count} 筆｜每月 1、11、21 號更新"
    )
    title_budget = len(base_title) + 10
    footer_budget = len(footer_text)

    pages: list[list[tuple[str, str]]] = []
    current_fields: list[tuple[str, str]] = []
    current_chars = title_budget + len(summary_desc) + footer_budget

    for idx, item in enumerate(display_records, start=1):
        name, value = _format_record_field(idx, item, is_presale=is_presale)
        field_chars = len(name) + len(value)

        exceeds_count = len(current_fields) >= MAX_FIELDS_PER_EMBED
        exceeds_chars = current_fields and (current_chars + field_chars > MAX_EMBED_CHARS)

        if exceeds_count or exceeds_chars:
            pages.append(current_fields)
            current_fields = []
            current_chars = title_budget + footer_budget

        current_fields.append((name, value))
        current_chars += field_chars

    if current_fields:
        pages.append(current_fields)

    embeds: list[discord.Embed] = []
    total_pages = len(pages)
    for page_idx, page_fields in enumerate(pages, start=1):
        page_title = f"{base_title} ({page_idx}/{total_pages})" if total_pages > 1 else base_title
        embed = discord.Embed(
            title=_truncate(page_title, 256),
            description=summary_desc if page_idx == 1 else None,
            color=0x3498DB,
        )
        for name, value in page_fields:
            embed.add_field(name=name, value=value, inline=False)
        if page_idx == total_pages:
            embed.set_footer(text=footer_text)
        embeds.append(embed)

    return embeds


class HousePriceBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)

    async def on_ready(self):
        # Prevent re-execution if already sent
        if getattr(self, "_sent", False):
            return
        self._sent = True

        try:
            channel_id = int(os.getenv("DISCORD_CHANNEL_ID") or 0)
            channel = self.get_channel(channel_id)
            if not channel:
                print(f"❌ Channel ID {channel_id} not found.")
                return

            # Fetch real estate data for multiple regions
            results = process_data()

            for file_key, records, excel_path, config, summary in results:
                embeds = build_embeds_for_result(file_key, records, config, summary)
                for embed in embeds:
                    await channel.send(embed=embed)
                if excel_path:
                    await channel.send("完整檔案：", file=discord.File(excel_path))
        finally:
            # Close bot after processing all results (even if channel not found or an error occurs)
            await self.close()


def run_dry_run(offline: bool = False):
    """Run data processing and preview Discord embeds locally without sending to Discord."""
    results = process_data(offline=offline, save_excel=False)
    for file_key, records, _, config, summary in results:
        embeds = build_embeds_for_result(file_key, records, config, summary)
        print("\n" + "=" * 60)
        print(f"File: {file_key} | Total records: {summary.get('total_count', 0)} | Pages: {len(embeds)}")
        for i, embed in enumerate(embeds, start=1):
            print(f"\n--- Embed {i}/{len(embeds)} ({len(embed.fields)} fields, {len(embed)}/6000 chars) ---")
            print(f"Title: {embed.title}")
            if embed.description:
                print(embed.description)
            for field in embed.fields[:2]:
                print(f"  [{field.name}]")
                for line in field.value.splitlines():
                    print(f"    {line}")
            if len(embed.fields) > 2:
                print(f"  ... ({len(embed.fields) - 2} more fields on this page)")
            if embed.footer and embed.footer.text:
                print(f"Footer: {embed.footer.text}")
    print("\n✅ Dry run completed (no messages sent to Discord).")


def main():
    parser = argparse.ArgumentParser(description="House Price Bot")
    parser.add_argument("--dry-run", action="store_true", help="Preview embeds locally without sending to Discord")
    parser.add_argument("--offline", action="store_true", help="Use latest local input/*.xls instead of downloading")
    args = parser.parse_args()

    if args.dry_run:
        run_dry_run(offline=args.offline)
        return

    # Get bot token from environment
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        print("❌ DISCORD_TOKEN not found.")
        return

    # Run the bot
    bot = HousePriceBot()
    bot.run(token)


if __name__ == "__main__":
    main()
