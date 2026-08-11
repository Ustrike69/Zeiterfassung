"""
Blueprint: Persönlicher Stundenplan (Liste + Kalender).
"""
from flask import Blueprint, request, render_template_string
from db import connect
from auth import login_required, current_user
from translations import t

my_schedule_bp = Blueprint("my_schedule", __name__)


def _day_schedule_summary(user_id: int, iso_date: str) -> dict:
    """Liefert für einen Tag: Arbeitszeiten, Berufsschule-Info, Feiertag,
    Abwesenheit, Sondereinsätze — als kompaktes dict für Liste/Kalender."""
    from app import (_get_day_blocks, _get_vocational_school_entry,
                      _is_holiday, _is_school_holiday)
    result = {"blocks": [], "vocational": None, "holiday": False,
              "absence": None, "overrides": [], "has_schedule": True}

    _sched_check_db = connect()
    _sched_row = _sched_check_db.execute(
        "SELECT mode FROM user_schedules WHERE user_id=? AND valid_from <= ? "
        "ORDER BY valid_from DESC LIMIT 1",
        (user_id, iso_date)
    ).fetchone()
    _sched_check_db.close()
    if not _sched_row or (_sched_row["mode"] or "weekly") != "daily":
        result["has_schedule"] = False

    db = connect()
    try:
        _ov_rows = db.execute(
            "SELECT ss.label, ss.time_from AS slot_tf, ss.time_to AS slot_tt "
            "FROM staffing_overrides so "
            "JOIN staffing_slots ss ON ss.id = so.slot_id "
            "WHERE so.user_id=? AND so.iso_date=? AND so.status IN ('assigned','confirmed')",
            (user_id, iso_date)
        ).fetchall()
    except Exception:
        _ov_rows = []
    for o in _ov_rows:
        result["overrides"].append({
            "label": o["label"],
            "time_from": o["slot_tf"], "time_to": o["slot_tt"],
        })

    if _is_holiday(iso_date, user_id):
        result["holiday"] = True
        db.close()
        return result

    try:
        ab = db.execute(
            "SELECT a.date_from, at.name FROM absences a "
            "JOIN absence_types at ON at.id=a.type_id "
            "WHERE a.user_id=? AND a.date_from<=? AND a.date_to>=?",
            (user_id, iso_date, iso_date)
        ).fetchone()
        if ab:
            result["absence"] = ab["name"]
            db.close()
            return result
    finally:
        db.close()

    voc = _get_vocational_school_entry(user_id, iso_date)
    if voc and not (_is_school_holiday(iso_date, user_id) and voc["schedule_type"] == "weekly"):
        result["vocational"] = voc
        if voc.get("work_time_from") and voc.get("work_time_to"):
            result["blocks"].append({
                "time_from": voc["work_time_from"], "time_to": voc["work_time_to"]
            })
        return result

    result["blocks"] = _get_day_blocks(user_id, iso_date)
    return result


def _fmt_day_text(summary: dict) -> str:
    """Formatiert einen Tages-Summary als kurzen Text, z.B.
    '8:00–13:00 und 15:00–18:00' oder 'Berufsschule' oder 'Urlaub'."""
    _ov_txt = ""
    if summary.get("overrides"):
        _ov_parts = ", ".join(
            f'{o["label"]} {o["time_from"][:5]}–{o["time_to"][:5]}'
            for o in summary["overrides"]
        )
        _ov_txt = f' ⭐ {_ov_parts}'

    if summary["holiday"]:
        return t("myschedule.holiday") + _ov_txt
    if summary["absence"]:
        return summary["absence"] + _ov_txt
    if summary["vocational"] and not summary["blocks"]:
        return t("myschedule.vocational") + _ov_txt
    if summary["vocational"] and summary["blocks"]:
        parts = " + ".join(f'{b["time_from"][:5]}–{b["time_to"][:5]}' for b in summary["blocks"])
        return f'{t("myschedule.vocational")} ({parts}){_ov_txt}'
    if summary["blocks"]:
        base = " und ".join(f'{b["time_from"][:5]}–{b["time_to"][:5]}' for b in summary["blocks"])
        return base + _ov_txt
    if summary.get("overrides"):
        return _ov_txt.strip()
    if not summary.get("has_schedule", True):
        return "–"
    return t("myschedule.free")


@my_schedule_bp.get("/my-schedule")
@login_required
def my_schedule_view():
    from app import bootstrap, layout, flash_html, APP_VERSION, _WD_DE
    import datetime, html as _html
    bootstrap()
    u = current_user()

    import datetime as _dt_check
    _sched_check2 = connect()
    _sched_row2 = _sched_check2.execute(
        "SELECT mode FROM user_schedules WHERE user_id=? AND valid_from <= ? "
        "ORDER BY valid_from DESC LIMIT 1",
        (u["id"], _dt_check.date.today().isoformat())
    ).fetchone()
    _sched_check2.close()
    _has_fixed_blocks = _sched_row2 and (_sched_row2["mode"] or "weekly") == "daily"

    if not _has_fixed_blocks:
        body = f"""
        {flash_html()}
        <div class="card">
          <h3 style="margin-top:0;">{t('nav.my_schedule')}</h3>
          <p style="color:var(--mu);">Dein Zeitschema arbeitet mit Wochenstunden statt
          festen Tagesblöcken — eine Schichtübersicht ist hier daher nicht sinnvoll.</p>
        </div>
        """
        return render_template_string(layout(t("nav.my_schedule"), body, u, APP_VERSION))

    view = request.args.get("view", "list")
    today = datetime.date.today()

    if view == "calendar":
        year = request.args.get("y", type=int, default=today.year)
        month = request.args.get("m", type=int, default=today.month)
        import calendar as _cal
        first_wd, days_in_month = _cal.monthrange(year, month)
        prev_month = (datetime.date(year, month, 1) - datetime.timedelta(days=1))
        next_month = (datetime.date(year, month, 28) + datetime.timedelta(days=7)).replace(day=1)

        cells = ""
        for _ in range(first_wd):
            cells += '<td></td>'
        for day_num in range(1, days_in_month + 1):
            d = datetime.date(year, month, day_num)
            iso = d.isoformat()
            summary = _day_schedule_summary(u["id"], iso)
            text = _fmt_day_text(summary)
            _is_today = d == today
            _bg = "background:color-mix(in srgb,var(--ac) 12%,transparent);" if _is_today else ""
            _icon = "🎓 " if summary.get("vocational") else ("🏖 " if summary["holiday"] else ("🚫 " if summary["absence"] else ""))
            cells += (
                f'<td style="padding:6px 4px;vertical-align:top;border:1px solid var(--bd);{_bg}">'
                f'<div style="font-weight:600;font-size:12px;">{day_num}</div>'
                f'<div style="font-size:10px;color:var(--mu);margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="{_html.escape(text)}">{_icon}{_html.escape(text)}</div>'
                f'</td>'
            )
            if (first_wd + day_num) % 7 == 0:
                cells += '</tr><tr>'

        body_inner = f"""
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap;">
          <a href="/my-schedule?view=calendar&y={prev_month.year}&m={prev_month.month}" class="btn btn-sm">◀</a>
          <strong>{t(f'month.{month}')} {year}</strong>
          <a href="/my-schedule?view=calendar&y={next_month.year}&m={next_month.month}" class="btn btn-sm">▶</a>
        </div>
        <table style="width:100%;border-collapse:collapse;font-size:12px;table-layout:fixed;">
          <colgroup>{"".join('<col style="width:14.2857%;">' for _ in range(7))}</colgroup>
          <thead><tr>{"".join(f"<th style='padding:4px;border:1px solid var(--bd);'>{d}</th>" for d in ["Mo","Di","Mi","Do","Fr","Sa","So"])}</tr></thead>
          <tbody><tr>{cells}</tr></tbody>
        </table>
        """
    else:
        _start_arg = request.args.get("start", "")
        try:
            _monday = datetime.date.fromisoformat(_start_arg)
            _monday = _monday - datetime.timedelta(days=_monday.weekday())
        except (ValueError, TypeError):
            _monday = today - datetime.timedelta(days=today.weekday())

        days = [_monday + datetime.timedelta(days=i) for i in range(28)]
        rows_html = ""
        for d in days:
            iso = d.isoformat()
            summary = _day_schedule_summary(u["id"], iso)
            text = _fmt_day_text(summary)
            wd_name = _WD_DE[d.weekday()]
            _is_today = d == today
            _row_bg = "background:color-mix(in srgb,var(--ac) 8%,transparent);" if _is_today else ""
            _icon = "🎓 " if summary.get("vocational") else ("🏖 " if summary["holiday"] else ("🚫 " if summary["absence"] else ""))
            rows_html += (
                f'<tr style="{_row_bg}">'
                f'<td style="padding:5px 8px;white-space:nowrap;">{wd_name}, {d.strftime("%d.%m.")}</td>'
                f'<td style="padding:5px 8px;">{_icon}{_html.escape(text)}</td>'
                f'</tr>'
            )

        _prev_start = (_monday - datetime.timedelta(days=28)).isoformat()
        _next_start = (_monday + datetime.timedelta(days=28)).isoformat()
        _this_start = (today - datetime.timedelta(days=today.weekday())).isoformat()
        _range_end = days[-1]
        _range_label = f'{_monday.strftime("%d.%m.")} – {_range_end.strftime("%d.%m.%Y")}'

        body_inner = f"""
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
          <a href="/my-schedule?view=list&start={_prev_start}" class="btn btn-sm">◀</a>
          <strong>{_range_label}</strong>
          <a href="/my-schedule?view=list&start={_next_start}" class="btn btn-sm">▶</a>
          <a href="/my-schedule?view=list&start={_this_start}" class="btn btn-sm">Heute</a>
        </div>
        <table style="width:100%;border-collapse:collapse;font-size:13px;">
          <tbody>{rows_html}</tbody>
        </table>
        """

    view_btns = f"""
    <div style="display:flex;gap:4px;">
      <a href="/my-schedule?view=list" class="btn btn-sm{' primary' if view!='calendar' else ''}">Liste</a>
      <a href="/my-schedule?view=calendar" class="btn btn-sm{' primary' if view=='calendar' else ''}">Kalender</a>
    </div>
    """

    body = f"""
    {flash_html()}
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
        <h3 style="margin:0;">{t('nav.my_schedule')}</h3>
        {view_btns}
      </div>
      {body_inner}
    </div>
    """
    return render_template_string(layout(t("nav.my_schedule"), body, u, APP_VERSION))
