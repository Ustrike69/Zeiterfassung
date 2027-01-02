#!/opt/zeiterfassung/.venv/bin/python3
"""
Isoliertes Test-Skript für kritische Berechnungsfunktionen.
Läuft gegen eine temporäre SQLite-Testdatenbank – NIEMALS gegen die echte zeiterfassung.db.
"""
import os
import sys
import tempfile

# ─── Temporäre Test-DB anlegen, BEVOR irgendwas importiert wird ───────────────
_tf = tempfile.NamedTemporaryFile(suffix='.db', delete=False, prefix='test_zeiterfassung_')
_tf.close()
TEST_DB = _tf.name
os.environ["ZEITERFASSUNG_DB"] = TEST_DB

sys.path.insert(0, '/opt/zeiterfassung')

import db as zdb
import app as zapp

# ─── Flask-g-Abhängigkeit in _get_app_config umgehen ──────────────────────────
def _mock_app_config():
    try:
        _db = zdb.connect()
        rows = _db.execute("SELECT key, value FROM app_config").fetchall()
        _db.close()
        return {r["key"]: r["value"] for r in rows}
    except Exception:
        return {"default_holiday_region": "DE-NW"}

zapp._get_app_config = _mock_app_config

# ─── Test-Infrastruktur ────────────────────────────────────────────────────────
_passed = 0
_failed = 0

def check(name, condition):
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  ✓ {name}")
    else:
        _failed += 1
        print(f"  ✗ {name} FEHLGESCHLAGEN")

def fresh_db():
    return zdb.connect()

def create_user(db, username, region='DE-NW', tracking_start='2026-01-01'):
    cur = db.execute(
        "INSERT INTO users (username, password_hash, tracking_start_date, holiday_region) "
        "VALUES (?, 'x', ?, ?)",
        (username, tracking_start, region)
    )
    db.commit()
    return cur.lastrowid

def insert_weekly_schedule(db, user_id, weekly=2400, mask=31,
                           mon=480, tue=480, wed=480, thu=480, fri=480,
                           block=1, valid_from='2026-01-01'):
    cur = db.execute(
        "INSERT INTO user_schedules "
        "(user_id, valid_from, mode, weekly_minutes, workdays_mask, "
        "mon_minutes, tue_minutes, wed_minutes, thu_minutes, fri_minutes, "
        "sat_minutes, sun_minutes, block_weekends_holidays) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,0,0,?)",
        (user_id, valid_from, 'weekly', weekly, mask, mon, tue, wed, thu, fri, block)
    )
    db.commit()
    return cur.lastrowid

def insert_daily_schedule(db, user_id, valid_from='2026-01-01', block=1):
    cur = db.execute(
        "INSERT INTO user_schedules "
        "(user_id, valid_from, mode, weekly_minutes, workdays_mask, "
        "mon_minutes, tue_minutes, wed_minutes, thu_minutes, fri_minutes, "
        "sat_minutes, sun_minutes, block_weekends_holidays) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,0,0,?)",
        (user_id, valid_from, 'daily', 2400, 31, 480, 480, 480, 480, 480, block)
    )
    db.commit()
    return cur.lastrowid


try:
    # ─── Schema initialisieren ─────────────────────────────────────────────────
    zdb.init_db()
    zdb.seed_defaults()
    # schedule_daily_blocks + schedule_exceptions werden nur hier erzeugt:
    zapp._ensure_user_schedules_schema()

    # ══════════════════════════════════════════════════════════════════════════
    # 1. _expected_minutes_for_day
    # ══════════════════════════════════════════════════════════════════════════
    print("\n=== _expected_minutes_for_day ===")

    # Basis-User: Mo-Fr, 2400 min/Woche (=480 min/Tag)
    db = fresh_db()
    u_base = create_user(db, 'u_base')
    insert_weekly_schedule(db, u_base)
    db.close()

    # a) Normaler Werktag – Montag 2026-06-15
    check("a) Werktag Mo (2026-06-15): 2400/5 = 480 min",
          zapp._expected_minutes_for_day(u_base, '2026-06-15') == 480)

    # b) Wochenende – Samstag 2026-06-13
    check("b) Samstag (2026-06-13) → 0 min",
          zapp._expected_minutes_for_day(u_base, '2026-06-13') == 0)

    # c) Feiertag (in calendar_days eingetragen)
    db = fresh_db()
    db.execute(
        "INSERT OR REPLACE INTO calendar_days (day, region, is_holiday, is_weekend) "
        "VALUES ('2026-10-03', 'DE-NW', 1, 0)"
    )
    db.commit()
    db.close()
    check("c) Feiertag 2026-10-03 (is_holiday=1) → 0 min",
          zapp._expected_minutes_for_day(u_base, '2026-10-03') == 0)

    # d) Urlaub eingetragen – Montag 2026-06-15
    db = fresh_db()
    u_urlaub = create_user(db, 'u_urlaub')
    insert_weekly_schedule(db, u_urlaub)
    urlaub_id = db.execute("SELECT id FROM absence_types WHERE name='Urlaub'").fetchone()["id"]
    db.execute(
        "INSERT INTO absences (user_id, type_id, date_from, date_to, is_half_day) "
        "VALUES (?, ?, '2026-06-15', '2026-06-15', 0)", (u_urlaub, urlaub_id)
    )
    db.commit()
    db.close()
    check("d) Urlaub 2026-06-15 eingetragen → 0 min",
          zapp._expected_minutes_for_day(u_urlaub, '2026-06-15') == 0)

    # e) Berufsschule Ganztag (weekly Mi, kein work_time)
    db = fresh_db()
    u_bs_voll = create_user(db, 'u_bs_voll')
    insert_weekly_schedule(db, u_bs_voll)
    db.execute(
        "INSERT INTO vocational_school (user_id, schedule_type, weekday, note) "
        "VALUES (?, 'weekly', 2, 'BS-Ganztag')", (u_bs_voll,)
    )
    db.commit()
    db.close()
    # 2026-06-17 ist Mittwoch (weekday=2)
    check("e) BS Ganztag wöchentl. Mi (2026-06-17) → 0 min",
          zapp._expected_minutes_for_day(u_bs_voll, '2026-06-17') == 0)

    # f) Berufsschule Halbtag (work_time 13:00-17:00 = 240 min)
    db = fresh_db()
    u_bs_halb = create_user(db, 'u_bs_halb')
    insert_weekly_schedule(db, u_bs_halb)
    db.execute(
        "INSERT INTO vocational_school "
        "(user_id, schedule_type, weekday, work_time_from, work_time_to, note) "
        "VALUES (?, 'weekly', 2, '13:00', '17:00', 'BS-Halbtag')", (u_bs_halb,)
    )
    db.commit()
    db.close()
    check("f) BS Halbtag 13:00-17:00 (Mi 2026-06-17) → 240 min",
          zapp._expected_minutes_for_day(u_bs_halb, '2026-06-17') == 240)

    # g) Berufsschule + Feiertag an selben Tag → Feiertag (0 min), kein Fehler
    # 2026-10-05 ist Montag (Oct 3 = Sa, Oct 4 = So, Oct 5 = Mo)
    db = fresh_db()
    u_bs_fei = create_user(db, 'u_bs_fei')
    insert_weekly_schedule(db, u_bs_fei)
    db.execute(
        "INSERT INTO vocational_school (user_id, schedule_type, weekday, note) "
        "VALUES (?, 'weekly', 0, 'BS-Mo')", (u_bs_fei,)
    )
    db.execute(
        "INSERT OR REPLACE INTO calendar_days (day, region, is_holiday, is_weekend) "
        "VALUES ('2026-10-05', 'DE-NW', 1, 0)"
    )
    db.commit()
    db.close()
    check("g) BS + Feiertag 2026-10-05 (Mo): Feiertag hat Vorrang → 0 min",
          zapp._expected_minutes_for_day(u_bs_fei, '2026-10-05') == 0)

    # h) Berufsschule während Schulferien → normale Sollzeit (BS entfällt)
    # u_bs_voll hat BS weekly Mi; Schulferien 2026-06-29..2026-07-31
    # 2026-07-01 ist Mittwoch und liegt in Schulferien
    db = fresh_db()
    db.execute(
        "INSERT INTO school_holidays (region, name, date_from, date_to) "
        "VALUES ('DE-NW', 'Sommerferien-Test', '2026-06-29', '2026-07-31')"
    )
    db.commit()
    db.close()
    check("h) BS (weekly Mi) während Schulferien (2026-07-01) → normale Sollzeit 480 min",
          zapp._expected_minutes_for_day(u_bs_voll, '2026-07-01') == 480)

    # i) schedule_exceptions: 1./3. Mi mit Ausnahme-Zeit
    # Normale Blöcke Mi: 07:30-12:30 = 300 min
    # Ausnahme 1.+3. Mi:  07:00-12:30 = 330 min
    # 1. Mi Juni 2026 = 2026-06-03 → week_num=(3-1)//7+1=1 → Ausnahme
    # 2. Mi Juni 2026 = 2026-06-10 → week_num=(10-1)//7+1=2 → normal
    db = fresh_db()
    u_exc = create_user(db, 'u_exc')
    sched_id = insert_daily_schedule(db, u_exc)
    db.execute(
        "INSERT INTO schedule_daily_blocks (schedule_id, weekday, time_from, time_to, sort_order) "
        "VALUES (?, 2, '07:30', '12:30', 0)", (sched_id,)
    )
    db.execute(
        "INSERT INTO schedule_exceptions (schedule_id, weekday, nth_weeks, time_from, time_to) "
        "VALUES (?, 2, '1,3', '07:00', '12:30')", (sched_id,)
    )
    db.commit()
    db.close()
    check("i) 1. Mittwoch (2026-06-03): schedule_exception greift → 330 min",
          zapp._expected_minutes_for_day(u_exc, '2026-06-03') == 330)
    check("i) 2. Mittwoch (2026-06-10): kein Ausnahme → normale Blöcke → 300 min",
          zapp._expected_minutes_for_day(u_exc, '2026-06-10') == 300)

    # ══════════════════════════════════════════════════════════════════════════
    # 2. _slot_applies_on_date
    # ══════════════════════════════════════════════════════════════════════════
    print("\n=== _slot_applies_on_date ===")

    # a) Slot typ='vm', weekdays='0,1,2,3,4'
    slot_vm = {"weekdays": "0,1,2,3,4", "slot_type": "vm",
               "special_weekday": None, "nth_week": None}
    check("a) vm-Slot Mo-Fr: Montag 2026-06-15 → True",
          zapp._slot_applies_on_date(slot_vm, '2026-06-15') is True)
    check("a) vm-Slot Mo-Fr: Samstag 2026-06-13 → False",
          zapp._slot_applies_on_date(slot_vm, '2026-06-13') is False)

    # b) Slot typ='special', special_weekday=2 (Mi), nth_week='1,3'
    slot_sp = {"weekdays": "2", "slot_type": "special",
               "special_weekday": 2, "nth_week": "1,3"}
    check("b) special Mi 1./3.Woche: 1. Mi 2026-06-03 → True",
          zapp._slot_applies_on_date(slot_sp, '2026-06-03') is True)
    check("b) special Mi 1./3.Woche: 2. Mi 2026-06-10 → False",
          zapp._slot_applies_on_date(slot_sp, '2026-06-10') is False)

    # c) Plan mit Team-Feiertags-Region; Feiertag blockiert Slot
    # 2026-10-26 ist Montag (Oct 5=Mo + 3 Wochen = Oct 26=Mo)
    db = fresh_db()
    team_id = db.execute(
        "INSERT INTO teams (name, holiday_region) VALUES ('Testteam', 'DE-NW')"
    ).lastrowid
    plan_id = db.execute(
        "INSERT INTO staffing_plans (team_id, name, active) VALUES (?, 'Testplan', 1)",
        (team_id,)
    ).lastrowid
    db.execute(
        "INSERT OR REPLACE INTO calendar_days (day, region, is_holiday, is_weekend) "
        "VALUES ('2026-10-26', 'DE-NW', 1, 0)"
    )
    db.commit()
    db.close()
    slot_plan = {"weekdays": "0,1,2,3,4", "slot_type": "vm",
                 "special_weekday": None, "nth_week": None}
    check("c) plan_id: Feiertag-Mo 2026-10-26 in Team-Region DE-NW → False",
          zapp._slot_applies_on_date(slot_plan, '2026-10-26', plan_id=plan_id) is False)
    check("c) plan_id: normaler Mo 2026-06-15 → True",
          zapp._slot_applies_on_date(slot_plan, '2026-06-15', plan_id=plan_id) is True)

    # ══════════════════════════════════════════════════════════════════════════
    # 3. _calc_balance_end_at
    # ══════════════════════════════════════════════════════════════════════════
    print("\n=== _calc_balance_end_at ===")

    # a) Startsaldo=0, Ist > Soll → positiver Saldo
    # Mo 2026-06-15: expected=480, actual=09:00-17:30=510 → delta=+30
    db = fresh_db()
    u_bal1 = create_user(db, 'u_bal1', tracking_start='2026-06-15')
    insert_weekly_schedule(db, u_bal1)
    db.execute(
        "INSERT INTO time_blocks (user_id, day, time_in, time_out, break_minutes) "
        "VALUES (?, '2026-06-15', '09:00', '17:30', 0)", (u_bal1,)
    )
    db.commit()
    db.close()
    check("a) Ist(510)>Soll(480): Saldo = +30 min",
          zapp._calc_balance_end_at(u_bal1, '2026-06-15') == 30)

    # b) Mit balance_adjustment: Saldo = 30 + (-480) = -450
    db = fresh_db()
    db.execute(
        "INSERT INTO balance_adjustments (user_id, minutes, reason, adjustment_date) "
        "VALUES (?, -480, 'Auszahlung Test', '2026-06-15')", (u_bal1,)
    )
    db.commit()
    db.close()
    check("b) balance_adjustment -480 min: Saldo = 30 - 480 = -450 min",
          zapp._calc_balance_end_at(u_bal1, '2026-06-15') == -450)

    # c) start_balance berücksichtigt
    # Tracking-Start = So 2026-06-14 (Wochenende): expected=0, actual=0 → delta=0
    # Saldo = start_balance (120) + delta (0) = 120
    db = fresh_db()
    u_bal2 = create_user(db, 'u_bal2', tracking_start='2026-06-14')
    insert_weekly_schedule(db, u_bal2)
    db.commit()
    db.close()
    zapp._set_start_balance_minutes(u_bal2, 120)
    check("c) start_balance=120, Sonntag (delta=0): Saldo = 120 min",
          zapp._calc_balance_end_at(u_bal2, '2026-06-14') == 120)

    # ══════════════════════════════════════════════════════════════════════════
    # 4. Urlaubsübertrag ins neue Jahr
    # ══════════════════════════════════════════════════════════════════════════
    print("\n=== _vacation_calc: Urlaubsübertrag ===")
    import datetime as dt
    import json
    import backup as zbackup
    import bot as zbot

    zapp._ensure_vacation_schema()
    zapp._ensure_vacation_carryover_schema()
    JAN = dt.date(2027, 1, 2)
    APR = dt.date(2027, 4, 1)

    def sql(statement, *args):
        db = fresh_db()
        db.execute(statement, args)
        db.commit()
        db.close()

    def add_vacation(uid, start, workdays):
        """Urlaub ab `start` über `workdays` Werktage (Mo-Fr)."""
        d = dt.date.fromisoformat(start)
        last, n = d, 0
        while n < workdays:
            if d.weekday() < 5:
                last, n = d, n + 1
            d += dt.timedelta(days=1)
        sql("INSERT INTO absences (user_id, type_id, date_from, date_to, is_half_day) "
            "SELECT ?, id, ?, ?, 0 FROM absence_types WHERE name='Urlaub'",
            uid, start, last.isoformat())

    def vac_user(name, ent=24, carry=2, taken=24, exc_years=(2026,), start='2026-01-01', row=True):
        db = fresh_db()
        uid = create_user(db, name, tracking_start=start)
        insert_weekly_schedule(db, uid)
        db.close()
        sql("INSERT INTO user_vacation_entitlement (user_id, days, valid_from) VALUES (?,?,'2026-01-01')", uid, ent)
        if row:
            zapp._set_vacation_year(uid, 2026, ent, carry)
        if exc_years:
            sql("UPDATE users SET vacation_carryover_exception=1 WHERE id=?", uid)
            for y in exc_years:
                zapp._upsert_vacation_carryover_override(uid, y, carry, None, '')
        if taken:
            add_vacation(uid, '2026-06-01', taken)
        return uid

    calc = zapp._vacation_calc

    u = vac_user('v_a')
    r26, r27 = calc(u, 2026, today=JAN), calc(u, 2027, today=JAN)
    check("a) 2026: Rest 2, Ausnahme aktiv",
          r26["remaining_total"] == 2 and r26["carryover_exception"] is True)
    check("a) 2027: Übertrag 2 automatisch, keine Ausnahme",
          r27["carryover"] == 2 and r27["effective_carryover"] == 2
          and not r27["carryover_manual"] and r27["carryover_exception"] is False)

    r = calc(u, 2027, today=APR)
    check("b) 01.04.2027 ohne Urlaub bis 31.03.: 2 Tage verfallen",
          r["effective_carryover"] == 0 and r["carryover_forfeited"] == 2 and r["remaining_total"] == 24)

    u = vac_user('v_c')
    add_vacation(u, '2027-03-30', 5)
    r = calc(u, 2027, today=APR)
    check("c) Urlaubsbeginn bis 31.03.: Übertrag bleibt", r["effective_carryover"] == 2)
    u = vac_user('v_c2')
    add_vacation(u, '2027-03-31', 1)
    check("c) nur 1 Tag angetreten: 1 Tag bleibt",
          calc(u, 2027, today=APR)["effective_carryover"] == 1)

    u = vac_user('v_d', ent=39, taken=43)
    check("d) Vorjahr überzogen (41 verfügbar, 43 genommen): Übertrag 0",
          calc(u, 2027, today=JAN)["carryover"] == 0)

    u = vac_user('v_e')
    zapp._set_vacation_year(u, 2027, 24, 0)
    r = calc(u, 2027, today=JAN)
    check("e) manuelle 0 bleibt 0", r["carryover"] == 0 and r["carryover_manual"])
    zapp._set_vacation_year(u, 2027, 25)
    r = calc(u, 2027, today=JAN)
    check("e) Anspruch speichern ohne Übertrag: manuelle 0 bleibt",
          r["carryover"] == 0 and r["carryover_manual"] and r["entitlement"] == 25)
    zapp._set_vacation_year(u, 2027, 25, None)
    check("e) leeres Feld stellt zurück auf automatisch", calc(u, 2027, today=JAN)["carryover"] == 2)

    u = vac_user('v_f')
    zapp._set_vacation_year(u, 2027, 26)
    r = calc(u, 2027, today=JAN)
    check("f) nur Anspruch speichern: Übertrag bleibt automatisch",
          r["carryover"] == 2 and not r["carryover_manual"])
    add_vacation(u, '2026-12-01', 1)
    check("f) spätere Abwesenheit im Vorjahr ändert den Übertrag",
          calc(u, 2027, today=JAN)["carryover"] == 1)

    parse = zapp._parse_carryover_field
    check("f) Formularfeld: fehlt/ohne Recht = unverändert, leer = automatisch, 0 = manuell",
          parse({}) is zapp._KEEP_CARRYOVER and parse({"carryover_days": "3"}, False) is zapp._KEEP_CARRYOVER
          and parse({"carryover_days": ""}) is None and parse({"carryover_days": "0"}) == 0.0)

    u = vac_user('v_g', exc_years=(2027,))
    check("g) Eintrag nur für 2027: Ausnahme 2027, nicht 2026",
          calc(u, 2027, today=APR)["carryover_exception"] and not calc(u, 2026, today=APR)["carryover_exception"])

    u = vac_user('v_h', taken=0, exc_years=(), start='2026-08-01', row=False)
    check("h) Startjahr ohne Urlaubszeile: kein automatischer Übertrag",
          calc(u, 2027, today=JAN)["carryover"] == 0)
    zapp._set_vacation_year(u, 2026, 10)
    check("h) Startjahr mit Urlaubszeile: Rest wird übertragen",
          calc(u, 2027, today=JAN)["carryover"] == 10)
    check("h) Jahr vor tracking_start_date: 0", calc(u, 2025, today=JAN)["carryover"] == 0)

    u = vac_user('v_i', taken=20, exc_years=())
    r28 = calc(u, 2028, today=dt.date(2028, 1, 2))
    check("i) über zwei Jahre: verfallene Tage zählen nicht doppelt", r28["carryover"] == 24)

    u = vac_user('v_j', taken=20, exc_years=())
    sql("UPDATE users SET tracking_start_date=NULL WHERE id=?", u)
    check("j) ohne tracking_start_date: ab erstem Jahr mit Daten",
          calc(u, 2027, today=JAN)["carryover"] == 4 and calc(u, 2026, today=JAN)["carryover"] == 2
          and calc(u, 2025, today=JAN)["carryover"] == 0)

    u = vac_user('v_k')
    with zapp.app.app_context():
        web = [calc(u, y) for y in (2026, 2027)]
    check("k) Bot und Web liefern dieselben Werte", [zbot._vacation_calc(u, y) for y in (2026, 2027)] == web)

    zapp._set_vacation_year(u, 2027, 24)
    zapp._set_vacation_year(u, 2028, 24, 0)
    data, _ = zbackup.export_user_data(u)
    db = fresh_db()
    target = create_user(db, 'v_l')
    db.close()
    zbackup.import_user_data(data, target)

    def stored(uid):
        db = fresh_db()
        rows = db.execute("SELECT year, carryover_days, carryover_manual FROM user_vacation_year "
                          "WHERE user_id=? ORDER BY year", (uid,)).fetchall()
        db.close()
        return [tuple(x) for x in rows]

    check("l) Backup Export/Import behält carryover_manual",
          stored(target) == stored(u) == [(2026, 2.0, 1), (2027, 0.0, 0), (2028, 0.0, 1)])
    old = json.loads(data)
    for row in old["user_vacation_year"]:
        del row["carryover_manual"]
    db = fresh_db()
    target2 = create_user(db, 'v_l2')
    db.close()
    zbackup.import_user_data(json.dumps(old).encode(), target2)
    check("l) Backup ohne carryover_manual gilt als manuell",
          [x[2] for x in stored(target2)] == [1, 1, 1])

    u = vac_user('v_n', carry=5, taken=20, exc_years=())
    check("n) in 2026 verfallener Übertrag fließt nicht nach 2027",
          calc(u, 2026, today=JAN)["carryover_forfeited"] == 5 and calc(u, 2027, today=JAN)["carryover"] == 4)

    def add_half_day(uid, day):
        sql("INSERT INTO absences (user_id, type_id, date_from, date_to, is_half_day) "
            "SELECT ?, id, ?, ?, 1 FROM absence_types WHERE name='Urlaub'", uid, day, day)

    u = vac_user('v_o', taken=22, exc_years=())
    add_half_day(u, '2026-02-02')
    add_half_day(u, '2026-09-01')
    r26 = calc(u, 2026, today=JAN)
    check("o) halber Tag zählt 0,5", r26["used_total"] == 23 and r26["carryover_started"] == 0.5)
    r = calc(u, 2027, today=JAN)
    # 24 Anspruch + 0,5 angetretener Übertrag - 23 genommen
    check("o) halber Tag im Übertrag", r["carryover"] == 1.5)
    add_half_day(u, '2027-03-01')
    r = calc(u, 2027, today=APR)
    check("o) halber Tag bis 31.03. angetreten",
          r["effective_carryover"] == 0.5 and r["used_total"] == 0.5 and r["remaining_total"] == 24)

    u = vac_user('v_p', taken=0, exc_years=(), start='2027-03-01', row=False)
    check("p) Start im laufenden Jahr: Übertrag 0", calc(u, 2027, today=APR)["carryover"] == 0)

    # ── Feld "Übertragstage" in der Benutzerbearbeitung ──
    zapp._bootstrap_done = True
    zapp.app.config["TESTING"] = True
    admin = vac_user('v_admin', taken=0, exc_years=())
    sql("UPDATE users SET is_admin=1, admin_role='sysadmin' WHERE id=?", admin)
    client = zapp.app.test_client()
    with client.session_transaction() as se:
        se["user_id"] = admin
    year = dt.date.today().year

    def one(statement, *args):
        db = fresh_db()
        row = db.execute(statement, args).fetchone()
        db.close()
        return tuple(row) if row else None

    def state(uid):
        return (one("SELECT entitlement_days, carryover_days, carryover_manual FROM user_vacation_year "
                    "WHERE user_id=? AND year=?", uid, year),
                one("SELECT vacation_carryover_exception FROM users WHERE id=?", uid)[0])

    def submit(uid, value):
        client.post(f"/admin/users/{uid}/edit",
                    data={"_section": "carryover", "year": str(year), "carryover_days": value})
        return state(uid)

    u = vac_user('v_q', exc_years=(2026,))
    zapp._set_vacation_year(u, year, 26)
    check("q) Zahl: manuell, Anspruch und Ausnahme-Schalter unverändert", submit(u, "3") == ((26.0, 3.0, 1), 1))
    check("q) 0: manuelle 0", submit(u, "0") == ((26.0, 0.0, 1), 1))
    check("q) leer: wieder automatisch", submit(u, "") == ((26.0, 0.0, 0), 1))
    check("q) ungültige Eingabe ändert nichts", submit(u, "-1") == ((26.0, 0.0, 0), 1))
    u = vac_user('v_r', exc_years=())
    check("r) leer ohne Jahreszeile: keine Zeile, Schalter aus", submit(u, "") == (None, 0))
    check("r) Zahl ohne Jahreszeile: Anspruch bleibt Vorgabe",
          submit(u, "4") == ((0.0, 4.0, 1), 0) and calc(u, year)["entitlement"] == 24)
    u = vac_user('v_s', taken=0, exc_years=(), start=f'{year - 1}-08-01', row=False)
    zapp._set_vacation_carryover(u, year - 1, 0)
    check("s) Startjahr: nur Übertrag gespeichert zählt nicht als Anspruch",
          calc(u, year, today=dt.date(year, 1, 2))["carryover"] == 0)
    page = client.get(f"/admin/users/{u}/edit").get_data(as_text=True)
    check("t) Formular: Feld carryover_days mit Hilfetext",
          'name="carryover_days"' in page and "Leer lassen = automatisch (Rest des Vorjahres)" in page
          and 'name="vacation_carryover_exception"' not in page)

    main_db = zdb.DB_FILENAME
    legacy = main_db + ".legacy"
    zdb.DB_FILENAME = legacy
    try:
        sql("CREATE TABLE user_vacation_year (user_id INTEGER, year INTEGER, entitlement_days REAL, "
            "carryover_days REAL NOT NULL DEFAULT 0, updated_at TEXT, PRIMARY KEY (user_id, year))")
        sql("INSERT INTO user_vacation_year (user_id, year, entitlement_days) VALUES (1, 2026, 24)")
        zdb.ensure_vacation_year_schema()
        sql("INSERT INTO user_vacation_year (user_id, year, entitlement_days) VALUES (1, 2027, 24)")
        zdb.ensure_vacation_year_schema()
        check("m) Migration: Bestand = manuell, nur einmalig",
              [x[2] for x in stored(1)] == [1, 0])
        before = stored(1)
        zdb.ensure_vacation_year_schema()
        check("m) Migration idempotent: gleicher Zustand", stored(1) == before)
    finally:
        zdb.DB_FILENAME = main_db
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(legacy + suffix):
                os.unlink(legacy + suffix)

    # ══════════════════════════════════════════════════════════════════════════
    # Ergebnis
    # ══════════════════════════════════════════════════════════════════════════
    print(f"\n{_passed} bestanden, {_failed} fehlgeschlagen")

finally:
    try:
        os.unlink(TEST_DB)
    except Exception:
        pass

sys.exit(1 if _failed > 0 else 0)
