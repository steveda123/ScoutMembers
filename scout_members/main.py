from __future__ import annotations

import html
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable

from nicegui import events, ui, run

from scout_members import address_lookup
from scout_members import db
from scout_members import mail as mail_mod


def _adult_section_initials(m: dict[str, Any]) -> str:
    """First letter of each section the adult belongs to, in Joeys→Rovers order."""
    have = set(m.get("sections") or [])
    return "".join(s[0] for s in db.SECTION_ORDER if s in have)


def _youth_section_letter(m: dict[str, Any]) -> str:
    """First letter of the member's section (Joeys→Rovers order); one letter for picker labels."""
    have = set(m.get("sections") or [])
    for s in db.SECTION_ORDER:
        if s in have:
            return s[0]
    for s in sorted(have):
        if s:
            return s[0]
    return ""


def _group_youth_by_section(members: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """Active youth only; adults and archived members are listed elsewhere."""
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unassigned: list[dict[str, Any]] = []
    for m in members:
        if m.get("is_adult") or m.get("archived"):
            continue
        secs = m.get("sections") or []
        if not secs:
            unassigned.append(m)
            continue
        for sec in secs:
            buckets[sec].append(m)

    def sort_rows(rows: list[dict[str, Any]]) -> None:
        rows.sort(key=lambda x: (x["last_name"].lower(), x["first_name"].lower()))

    ordered: list[tuple[str, list[dict[str, Any]]]] = []
    for sec in db.SECTION_ORDER:
        if buckets.get(sec):
            sort_rows(buckets[sec])
            ordered.append((sec, buckets[sec]))
    for sec, rows in buckets.items():
        if sec not in db.SECTION_ORDER and sec:
            sort_rows(rows)
            ordered.append((sec, rows))
    if unassigned:
        sort_rows(unassigned)
        ordered.append(("Unassigned", unassigned))
    return ordered


def _event_picker_options(members: list[dict[str, Any]]) -> dict[int, str]:
    """NiceGUI maps option keys → displayed labels; keys must be member ids."""
    _ADULT_ICON = "\U0001f464 "  # person silhouette before adult names in picker
    base_names = [f"{m['first_name']} {m['last_name']}".strip() for m in members]
    cnt = Counter(base_names)
    n_used: dict[str, int] = {}
    options: dict[int, str] = {}
    for m in members:
        base = f"{m['first_name']} {m['last_name']}".strip()
        mid = int(m["id"])
        if cnt[base] == 1:
            label = base
        else:
            n_used[base] = n_used.get(base, 0) + 1
            n = n_used[base]
            label = base if n == 1 else f"{base} ({n})"
        if m.get("is_adult"):
            label = f"{_ADULT_ICON}{label}"
        else:
            letter = _youth_section_letter(m)
            if letter:
                label = f"{letter} {label}"
        options[mid] = label
    return options


def _confirm_action(
    title: str,
    message: str,
    *,
    danger_label: str,
    on_confirm: Callable[[], None],
) -> None:
    with ui.dialog() as dlg, ui.card().classes("w-full max-w-sm"):
        ui.label(title).classes("text-h6")
        ui.label(message)
        with ui.row().classes("w-full justify-end q-gutter-sm q-mt-md"):
            ui.button("Cancel", on_click=dlg.close).props("flat")

            def go() -> None:
                dlg.close()
                on_confirm()

            ui.button(danger_label, on_click=go).props("color=negative flat")
    dlg.open()


def _open_path(path: Path) -> None:
    if path.is_file():
        os.startfile(str(path.resolve()))


def _remove_attendee(event_id: int, member_id: int, refresh: Callable[[], None]) -> None:
    db.remove_attendee(event_id, member_id)
    ui.notify("Removed from event", type="info")
    refresh()


def _collect_event_recipients(
    attendees: list[dict[str, Any]],
    *,
    include_attendee_emails: bool,
    include_parent_emails: bool,
    include_adult_emails: bool,
) -> list[str]:
    member_emails: list[str] = []
    parent_emails: list[str] = []
    adult_emails: list[str] = []
    for a in attendees:
        if include_attendee_emails and (a.get("member_email") or "").strip():
            member_emails.append(a["member_email"].strip())
        if include_parent_emails and (a.get("parent_email") or "").strip():
            parent_emails.append(a["parent_email"].strip())
        if include_adult_emails and a.get("is_adult") and (a.get("member_email") or "").strip():
            adult_emails.append(a["member_email"].strip())
    combined: list[str] = []
    if include_attendee_emails:
        combined.extend(member_emails)
    if include_parent_emails:
        combined.extend(parent_emails)
    if include_adult_emails:
        combined.extend(adult_emails)
    return mail_mod.normalize_emails(combined)


def build_app_shell() -> None:
    main_area = ui.column().classes("w-full flex-grow q-pa-md")

    def clear_main() -> None:
        main_area.clear()

    def open_members_view() -> None:
        clear_main()
        with main_area:
            _render_members_view(lambda: open_members_view())

    def open_events_list() -> None:
        clear_main()
        with main_area:
            _render_events_list(lambda eid: open_event_detail(eid))

    def open_event_detail(event_id: int) -> None:
        clear_main()
        with main_area:
            _render_event_detail(
                event_id,
                back=lambda: open_events_list(),
                refresh=lambda: open_event_detail(event_id),
            )

    def open_settings() -> None:
        clear_main()
        with main_area:
            _render_smtp_settings()

    with ui.header().classes("items-center justify-between bg-primary text-white"):
        ui.label("Membership database").classes("text-h6 q-px-md")
        with ui.row():
            ui.button("Members", on_click=open_members_view).props("flat color=white")
            ui.button("Events", on_click=open_events_list).props("flat color=white")
            ui.button("Email (SMTP)", on_click=open_settings).props("flat color=white")

    open_members_view()


def _render_members_view(on_refresh: Callable[[], None]) -> None:
    search = ui.input("Search by name").classes("w-full max-w-md").props(
        "dense outlined clearable debounce=300"
    )
    ui.button("Add member", icon="person_add", on_click=lambda: _member_dialog(None, on_refresh))
    list_container = ui.column().classes("w-full q-mt-md gap-y-4")

    @ui.refreshable
    def member_list() -> None:
        list_container.clear()
        q = search.value or ""
        members = db.list_members(q)
        active = [m for m in members if not m.get("archived")]
        archived_members = [m for m in members if m.get("archived")]
        archived_members.sort(
            key=lambda x: (x["first_name"].lower(), x["last_name"].lower())
        )
        adults = [m for m in active if m.get("is_adult")]
        adults.sort(key=lambda x: (x["last_name"].lower(), x["first_name"].lower()))
        grouped = _group_youth_by_section(active)
        with list_container:
            if not adults and not grouped and not archived_members:
                ui.label("No members match your search.").classes("text-grey")
                return
            if adults:
                ui.label("Adults").classes("text-subtitle1 text-weight-bold q-mt-sm")
                with ui.column().classes("w-full gap-y-1"):
                    for m in adults:
                        mid = int(m["id"])
                        initials = _adult_section_initials(m)
                        tip = ", ".join(
                            s for s in db.SECTION_ORDER if s in (m.get("sections") or [])
                        )
                        with ui.row().classes(
                            "w-full items-center q-py-xs q-px-sm rounded-borders cursor-pointer "
                            "hover:bg-grey-2"
                        ):
                            ui.label(initials or "—").classes(
                                "text-grey-8 text-weight-medium text-caption w-8 text-center"
                            ).tooltip(tip or "No sections assigned")
                            (
                                ui.label(f"{m['first_name']} {m['last_name']}")
                                .classes("flex-grow")
                                .on(
                                    "click",
                                    lambda _, i=mid: _member_dialog(i, on_refresh),
                                )
                            )
                            if db.has_medical(m.get("medical_conditions")):
                                ui.icon("medical_services", size="sm").classes(
                                    "text-red-8"
                                ).tooltip("Has medical information on file")
                            ui.button(
                                icon="edit",
                                on_click=lambda _, i=mid: _member_dialog(i, on_refresh),
                            ).props("flat dense round")
            for section, rows in grouped:
                ui.label(section).classes("text-subtitle1 text-weight-bold q-mt-sm")
                with ui.column().classes("w-full gap-y-1"):
                    for m in rows:
                        mid = int(m["id"])
                        with ui.row().classes(
                            "w-full items-center q-py-xs q-px-sm rounded-borders cursor-pointer "
                            "hover:bg-grey-2"
                        ):
                            ui.label("").classes("w-8")
                            (
                                ui.label(f"{m['first_name']} {m['last_name']}")
                                .classes("flex-grow")
                                .on(
                                    "click",
                                    lambda _, i=mid: _member_dialog(i, on_refresh),
                                )
                            )
                            if db.has_medical(m.get("medical_conditions")):
                                ui.icon("medical_services", size="sm").classes(
                                    "text-red-8"
                                ).tooltip("Has medical information on file")
                            ui.button(
                                icon="edit",
                                on_click=lambda _, i=mid: _member_dialog(i, on_refresh),
                            ).props("flat dense round")
            if archived_members:
                ui.label("Archived").classes("text-subtitle1 text-weight-bold q-mt-sm")
                with ui.column().classes("w-full gap-y-1"):
                    for m in archived_members:
                        mid = int(m["id"])
                        initials = _adult_section_initials(m)
                        tip = ", ".join(
                            s for s in db.SECTION_ORDER if s in (m.get("sections") or [])
                        )
                        with ui.row().classes(
                            "w-full items-center q-py-xs q-px-sm rounded-borders cursor-pointer "
                            "hover:bg-grey-2"
                        ):
                            ui.label(initials or "—").classes(
                                "text-grey-8 text-weight-medium text-caption w-8 text-center"
                            ).tooltip(tip or "No sections assigned")
                            (
                                ui.label(f"{m['first_name']} {m['last_name']}")
                                .classes("flex-grow")
                                .on(
                                    "click",
                                    lambda _, i=mid: _member_dialog(i, on_refresh),
                                )
                            )
                            if db.has_medical(m.get("medical_conditions")):
                                ui.icon("medical_services", size="sm").classes(
                                    "text-red-8"
                                ).tooltip("Has medical information on file")
                            ui.button(
                                icon="edit",
                                on_click=lambda _, i=mid: _member_dialog(i, on_refresh),
                            ).props("flat dense round")

    member_list()

    def on_search(_: Any = None) -> None:
        member_list.refresh()

    search.on("update:model-value", on_search)


def _member_dialog(member_id: int | None, on_saved: Callable[[], None]) -> None:
    row = db.get_member(member_id) if member_id else None
    sec_list = row["sections"] if row else []
    if not sec_list and row and (row.get("section") or "").strip():
        sec_list = [(row.get("section") or "").strip()]
    data = {
        "sections": sec_list,
        "is_adult": bool(row["is_adult"]) if row else False,
        "first_name": row["first_name"] if row else "",
        "last_name": row["last_name"] if row else "",
        "address_line1": (row.get("address_line1") or row.get("address") or "") if row else "",
        "address_line2": row.get("address_line2") or "" if row else "",
        "suburb": row.get("suburb") or "" if row else "",
        "state": row.get("state") or "" if row else "",
        "postcode": row.get("postcode") or "" if row else "",
        "member_email": row["member_email"] if row else "",
        "parent_email": row["parent_email"] if row else "",
        "dob": row["dob"] if row else "",
        "gender": row["gender"] if row else "Not Disclosed",
        "medical_conditions": row["medical_conditions"] if row else "",
        "archived": bool(row.get("archived")) if row else False,
    }

    with ui.dialog() as dialog, ui.card().classes("w-full max-w-lg"):
        ui.label("Edit member" if member_id else "New member").classes("text-h6")
        is_adult = ui.checkbox("Adult", value=data["is_adult"])

        single_section = ui.select(
            db.SECTION_ORDER,
            value=data["sections"][0] if data["sections"] else db.SECTION_ORDER[0],
            label="Section",
        ).classes("w-full")
        multi_section = ui.select(
            db.SECTION_ORDER,
            multiple=True,
            value=data["sections"],
            label="Sections (select all that apply)",
        ).classes("w-full")

        def sync_section_controls(_: Any = None) -> None:
            adult = bool(is_adult.value)
            single_section.visible = not adult
            multi_section.visible = adult
            if adult:
                cur = single_section.value
                existing = multi_section.value
                if existing:
                    return
                if cur:
                    multi_section.value = [cur] if isinstance(cur, str) else list(cur or [])
                elif data["sections"]:
                    multi_section.value = list(data["sections"])
                else:
                    multi_section.value = []
                multi_section.update()
            else:
                mv = multi_section.value
                if mv and isinstance(mv, list) and len(mv) > 0:
                    single_section.value = mv[0]
                elif not single_section.value:
                    single_section.value = db.SECTION_ORDER[0]
                single_section.update()

        is_adult.on("update:model-value", sync_section_controls)
        sync_section_controls()

        first = ui.input("First name", value=data["first_name"]).classes("w-full")
        last = ui.input("Last name", value=data["last_name"]).classes("w-full")

        ui.label("Address").classes("text-subtitle2 q-mt-sm")
        addr_search = ui.input("Search address (start typing; uses internet lookup)").classes(
            "w-full"
        )
        addr_search.props("dense outlined debounce=400")
        suggest_box = ui.column().classes("w-full gap-y-1")

        line1 = ui.input("Address line 1", value=data["address_line1"]).classes("w-full")
        line2 = ui.input("Address line 2", value=data["address_line2"]).classes("w-full")
        suburb = ui.input("Suburb", value=data["suburb"]).classes("w-full")
        state = ui.input("State", value=data["state"]).classes("w-full")
        postcode = ui.input("Post code", value=data["postcode"]).classes("w-full")

        def apply_suggestion(hit: dict[str, Any]) -> None:
            line1.value = hit.get("address_line1") or ""
            line2.value = hit.get("address_line2") or ""
            suburb.value = hit.get("suburb") or ""
            state.value = hit.get("state") or ""
            postcode.value = hit.get("postcode") or ""
            line1.update()
            line2.update()
            suburb.update()
            state.update()
            postcode.update()
            suggest_box.clear()
            ui.notify("Address fields filled — adjust if needed.", type="positive")

        async def run_addr_lookup(_: Any = None) -> None:
            q = (addr_search.value or "").strip()
            suggest_box.clear()
            if len(q) < 3:
                return
            hits = await run.io_bound(address_lookup.search_addresses, q)
            with suggest_box:
                if not hits:
                    ui.label("No suggestions — try a different search.").classes("text-caption text-grey")
                    return
                ui.label("Suggestions:").classes("text-caption")
                for h in hits:
                    ui.button(
                        h.get("label") or "",
                        on_click=lambda hh=h: apply_suggestion(hh),
                    ).props("align=left flat dense no-caps").classes("full-width justify-start")

        addr_search.on("update:model-value", run_addr_lookup)

        mem_email = ui.input("Member email", value=data["member_email"]).classes("w-full")
        par_email = ui.input("Parent / guardian email", value=data["parent_email"]).classes(
            "w-full"
        )
        dob = ui.input("Date of birth", value=data["dob"]).classes("w-full")
        dob.props("type=date")
        gender = ui.select(db.GENDERS, value=data["gender"], label="Gender").classes("w-full")
        archived_chk = ui.checkbox(
            "Archived (hidden from event picker until unchecked)",
            value=data["archived"],
        ).classes("w-full")

        with ui.expansion(
            "Medical information (click to expand)",
            icon="health_and_safety",
        ).classes("w-full text-weight-medium"):
            med = ui.textarea(
                "Medical conditions / notes",
                value=data["medical_conditions"],
            ).classes("w-full")
            ui.label(
                "Only people with access to this device should expand this section."
            ).classes("text-caption text-grey")

        with ui.row().classes("w-full justify-end q-gutter-sm q-mt-md"):
            if member_id:

                def do_delete() -> None:
                    db.delete_member(member_id)
                    ui.notify("Member removed", type="info")
                    dialog.close()
                    on_saved()

                def delete() -> None:
                    _confirm_action(
                        "Delete this member?",
                        "This permanently removes the member and cannot be undone.",
                        danger_label="Delete member",
                        on_confirm=do_delete,
                    )

                ui.button("Delete", on_click=delete).props("flat color=negative")
            ui.button("Cancel", on_click=dialog.close).props("flat")

            def save() -> None:
                if is_adult.value:
                    raw = multi_section.value
                    if isinstance(raw, str):
                        secs = [raw] if raw else []
                    else:
                        secs = list(raw or [])
                else:
                    one = single_section.value
                    secs = [one] if one else []

                payload = {
                    "sections": secs,
                    "is_adult": is_adult.value,
                    "first_name": first.value or "",
                    "last_name": last.value or "",
                    "address_line1": line1.value or "",
                    "address_line2": line2.value or "",
                    "suburb": suburb.value or "",
                    "state": state.value or "",
                    "postcode": postcode.value or "",
                    "member_email": mem_email.value or "",
                    "parent_email": par_email.value or "",
                    "dob": dob.value or "",
                    "gender": gender.value or "Not Disclosed",
                    "medical_conditions": med.value or "",
                    "archived": bool(archived_chk.value),
                }
                if not payload["first_name"].strip() or not payload["last_name"].strip():
                    ui.notify("First and last name are required.", type="warning")
                    return
                if not payload["sections"]:
                    ui.notify("Choose at least one section.", type="warning")
                    return
                if not payload["is_adult"] and len(payload["sections"]) != 1:
                    ui.notify("Youth members must have exactly one section.", type="warning")
                    return
                if member_id:
                    db.update_member(member_id, payload)
                else:
                    db.insert_member(payload)
                ui.notify("Saved", type="positive")
                dialog.close()
                on_saved()

            ui.button("Save", on_click=save, color="primary")

    dialog.open()


def _render_events_list(open_detail: Callable[[int], None]) -> None:
    ui.label("Events").classes("text-h5 q-mb-md")

    def new_event() -> None:
        eid = db.insert_event(
            {
                "title": "New event",
                "description": "",
                "location": "",
                "risk_assessment_text": "",
            }
        )
        open_detail(eid)

    ui.button("New event", icon="event", on_click=new_event)

    for ev in db.list_events():
        eid = int(ev["id"])

        def open_one(_: Any = None, i: int = eid) -> None:
            open_detail(i)

        with ui.card().classes("w-full cursor-pointer").on("click", open_one):
            ui.label(ev["title"]).classes("text-subtitle1")
            loc = (ev.get("location") or "").strip()
            if loc:
                ui.label(loc).classes("text-caption text-grey")


def _render_event_detail(
    event_id: int,
    back: Callable[[], None],
    refresh: Callable[[], None],
) -> None:
    ev = db.get_event(event_id)
    if not ev:
        ui.label("Event not found.")
        ui.button("Back", on_click=back)
        return

    with ui.row().classes("items-center q-gutter-sm flex-wrap"):
        ui.button("Back to events", icon="arrow_back", on_click=back).props("flat")

        def delete_event_confirmed() -> None:
            db.delete_event(event_id)
            ui.notify("Event deleted", type="info")
            back()

        ui.button("Delete event", icon="delete", on_click=lambda: _confirm_action(
            "Delete this event?",
            "This removes the event, its attendee list, and any attached risk-assessment files.",
            danger_label="Delete event",
            on_confirm=delete_event_confirmed,
        )).props("flat color=negative")

    title = ui.input("Title", value=ev["title"]).classes("w-full")
    desc = ui.textarea("Description", value=ev["description"] or "").classes("w-full")
    loc = ui.input("Location", value=ev["location"] or "").classes("w-full")
    risk_txt = ui.textarea(
        "Risk assessment (text)",
        value=ev["risk_assessment_text"] or "",
    ).classes("w-full")

    with ui.row().classes("items-center q-gutter-sm flex-wrap"):
        fn = ev.get("risk_file_original_name") or ""
        if fn:
            ui.label(f"Attached file: {fn}").classes("text-body2")
            p = db.event_risk_file_abs(ev)
            if p:
                ui.button("Open file", on_click=lambda: run.io_bound(_open_path, p)).props(
                    "outline dense"
                )

            def clear_f() -> None:
                db.clear_event_risk_file(event_id)
                ui.notify("Attachment removed", type="info")
                refresh()

            ui.button("Remove file", on_click=clear_f).props("flat dense color=negative")
        else:
            ui.label("No risk assessment file attached.").classes("text-caption")

    async def on_upload(e: events.UploadEventArguments) -> None:
        import tempfile

        tdir = Path(tempfile.mkdtemp())
        try:
            dest = tdir / e.file.name
            await e.file.save(dest)
            db.store_uploaded_risk_file(event_id, dest, e.file.name)
        finally:
            for child in tdir.glob("*"):
                child.unlink(missing_ok=True)
            tdir.rmdir()
        ui.notify("File attached", type="positive")
        refresh()

    ui.upload(on_upload=on_upload, auto_upload=True).props('label="Attach risk assessment file"')

    def save_meta() -> None:
        db.update_event(
            event_id,
            {
                "title": title.value or "",
                "description": desc.value or "",
                "location": loc.value or "",
                "risk_assessment_text": risk_txt.value or "",
            },
        )
        ui.notify("Event details saved", type="positive")
        refresh()

    ui.button("Save event details", on_click=save_meta, color="primary")

    ui.separator().classes("q-my-lg")
    ui.label("Attendees").classes("text-h6")

    pick_filter = ui.checkbox("Show adults only in picker")

    def pick_options() -> dict[int, str]:
        src = db.list_members_event_picker(adults_only=bool(pick_filter.value))
        return _event_picker_options(src)

    attendee_pick = ui.select(
        pick_options(),
        label="Add members",
        multiple=True,
        value=[],
    ).classes("w-full")

    def sync_pick_options() -> None:
        attendee_pick.options = pick_options()
        attendee_pick.update()

    pick_filter.on("update:model-value", lambda _: sync_pick_options())

    def add_selected() -> None:
        raw = attendee_pick.value
        if raw is None:
            ids: list[Any] = []
        elif isinstance(raw, list):
            ids = raw
        else:
            ids = [raw]
        blocked = 0
        for mid in ids:
            if not db.add_attendee(event_id, int(mid)):
                blocked += 1
        attendee_pick.value = []
        attendee_pick.update()
        if blocked:
            ui.notify(
                f"{blocked} member(s) could not be added (e.g. archived).",
                type="warning",
            )
        if len(ids) > blocked:
            ui.notify("Added to event", type="positive")
        refresh()

    ui.button("Add selected to this event", on_click=add_selected)

    def add_every_adult() -> None:
        for m in db.list_members_event_picker(adults_only=True):
            db.add_attendee(event_id, m["id"])
        ui.notify("All adult members added", type="positive")
        refresh()

    ui.button("Add every adult member", on_click=add_every_adult).props("outline")

    section_opts: dict[str, str] = {"all": "All youth sections"}
    for s in db.SECTION_ORDER:
        section_opts[s] = s

    with ui.column().classes("w-full"):
        attendee_section_filter = ui.select(
            section_opts,
            value="all",
            label="Filter listed youth by section (all adults always shown)",
        ).classes("w-full max-w-md")
        attendee_rows = ui.column().classes("w-full q-mt-sm")

        def _is_attendee_adult(a: dict[str, Any]) -> bool:
            return bool(a.get("is_adult"))

        def _attendee_visible_for_filter(a: dict[str, Any], filt: str) -> bool:
            if _is_attendee_adult(a):
                return True
            if filt == "all":
                return True
            secs = a.get("sections") or []
            return filt in secs

        def _attendee_row_label(a: dict[str, Any]) -> str:
            base = f"{a['first_name']} {a['last_name']}"
            if _is_attendee_adult(a):
                return f"{base} · Adult"
            letter = _youth_section_letter(a)
            return f"{letter} {base}" if letter else base

        def redraw_attendee_rows(filt: str | None = None) -> None:
            attendee_rows.clear()
            if filt is None:
                filt = str(
                    attendee_section_filter.value
                    if attendee_section_filter.value is not None
                    else "all"
                )
            attendees_all = db.list_attendees_for_event(event_id)
            visible = [a for a in attendees_all if _attendee_visible_for_filter(a, filt)]
            with attendee_rows:
                if not attendees_all:
                    ui.label("No attendees yet.").classes("text-grey")
                    return
                if not visible:
                    ui.label(
                        "No youth in this section for the current filter (adults are unchanged)."
                    ).classes("text-grey")
                    return
                for a in visible:
                    mid = int(a["id"])

                    def paid_change(
                        e: events.ValueChangeEventArguments[bool | None],
                        m: int = mid,
                    ) -> None:
                        db.set_attendee_paid(event_id, m, bool(e.value))

                    with ui.row().classes("w-full items-center q-py-xs border-b"):
                        ui.label(_attendee_row_label(a)).classes("flex-grow")
                        ui.checkbox("Paid", value=bool(a["paid"]), on_change=paid_change)
                        ui.button(
                            icon="delete",
                            on_click=lambda m=mid: _remove_attendee(event_id, m, refresh),
                        ).props("flat dense round color=negative")

        def on_section_filter_change(e: events.ValueChangeEventArguments[Any]) -> None:
            v = e.value
            new_filt = "all" if v is None or v == "" else str(v)
            redraw_attendee_rows(new_filt)

        attendee_section_filter.on_value_change(on_section_filter_change)
        redraw_attendee_rows()

    ui.separator().classes("q-my-lg")
    ui.label("Email attendees").classes("text-h6")
    ui.label(
        "Choose who should receive the message. Addresses are de-duplicated. "
        "Configure SMTP under Email (SMTP) in the header."
    ).classes("text-caption text-grey q-mb-sm")

    em_att = ui.checkbox("All attendee member emails", value=True)
    em_par = ui.checkbox("All parent / guardian emails", value=False)
    em_adu = ui.checkbox("Adult attendees only (member email)", value=False)
    em_sub = ui.input("Subject").classes("w-full")
    em_body = ui.textarea("Message").classes("w-full")
    preview = ui.label("").classes("text-caption")

    def update_preview() -> None:
        at = db.list_attendees_for_event(event_id)
        rec = _collect_event_recipients(
            at,
            include_attendee_emails=bool(em_att.value),
            include_parent_emails=bool(em_par.value),
            include_adult_emails=bool(em_adu.value),
        )
        preview.text = f"{len(rec)} recipient(s). " + (
            "; ".join(rec[:12]) + ("…" if len(rec) > 12 else "")
        )

    for el in (em_att, em_par, em_adu):
        el.on("update:model-value", lambda _: update_preview())
    update_preview()

    def send_mail() -> None:
        at = db.list_attendees_for_event(event_id)
        rec = _collect_event_recipients(
            at,
            include_attendee_emails=bool(em_att.value),
            include_parent_emails=bool(em_par.value),
            include_adult_emails=bool(em_adu.value),
        )
        if not rec:
            ui.notify("No recipients for the options you selected.", type="warning")
            return
        s = db.get_smtp_settings()
        try:
            port = int(s.get("smtp_port") or "587")
        except ValueError:
            port = 587
        use_tls = (s.get("smtp_use_tls") or "1").strip() not in ("0", "false", "no")
        try:
            mail_mod.send_smtp_email(
                host=s.get("smtp_host") or "",
                port=port,
                username=s.get("smtp_user") or "",
                password=s.get("smtp_password") or "",
                use_tls=use_tls,
                from_addr=s.get("from_address") or "",
                to_addrs=rec,
                subject=em_sub.value or "",
                body=em_body.value or "",
            )
        except Exception as ex:  # noqa: BLE001
            ui.notify(f"Send failed: {ex}", type="negative")
            return
        ui.notify("Email sent", type="positive")

    ui.button("Send email", on_click=send_mail, icon="email").props("color=primary")

    ui.separator().classes("q-my-lg")
    ui.label("Medical report for organisers").classes("text-h6")
    ui.label(
        "Lists medical notes for attendees who have information on file. "
        "Use Print from your browser if you open this in a window, or copy the text."
    ).classes("text-caption text-grey q-mb-sm")

    def show_medical_report() -> None:
        rows = db.list_attendees_for_event(event_id)
        lines = [
            "<h2>Medical information — event organisers</h2>",
            f"<p><strong>Event:</strong> {html.escape(ev['title'])}</p>",
            "<table border='1' cellspacing='0' cellpadding='6'>",
            "<tr><th>Name</th><th>Section</th><th>Medical</th></tr>",
        ]
        any_med = False
        for a in rows:
            med = (a.get("medical_conditions") or "").strip()
            if not med:
                continue
            any_med = True
            name = html.escape(f"{a['first_name']} {a['last_name']}")
            sec = html.escape(db.member_display_sections(a))
            lines.append(
                f"<tr><td>{name}</td><td>{sec}</td><td>{html.escape(med)}</td></tr>"
            )
        lines.append("</table>")
        if not any_med:
            lines.append("<p><em>No medical information recorded for attendees.</em></p>")

        with ui.dialog() as dlg, ui.card().classes("w-full max-w-3xl"):
            ui.html("".join(lines))
            with ui.row().classes("justify-end q-gutter-sm"):
                ui.button("Close", on_click=dlg.close).props("flat")
                ui.button("Print", on_click=lambda: ui.run_javascript("window.print()")).props(
                    "outline"
                )
        dlg.open()

    ui.button("Open medical report", on_click=show_medical_report, icon="assignment")


def _render_smtp_settings() -> None:
    ui.label("Outgoing email (SMTP)").classes("text-h5 q-mb-md")
    ui.label(
        "Used when you send email from an event. Typical providers: "
        "Outlook/365 (smtp.office365.com), Gmail (smtp.gmail.com with an app password)."
    ).classes("text-caption text-grey q-mb-md")

    s = db.get_smtp_settings()
    host = ui.input("SMTP host", value=s["smtp_host"]).classes("w-full max-w-lg")
    port = ui.input("SMTP port", value=s["smtp_port"]).classes("w-full max-w-lg")
    user = ui.input("SMTP username", value=s["smtp_user"]).classes("w-full max-w-lg")
    password = ui.input("SMTP password", value=s["smtp_password"], password=True).classes(
        "w-full max-w-lg"
    )
    use_tls = ui.checkbox("Use STARTTLS", value=(s.get("smtp_use_tls") or "1") not in ("0",))
    from_addr = ui.input("From address", value=s["from_address"]).classes("w-full max-w-lg")

    def save() -> None:
        db.save_smtp_settings(
            {
                "smtp_host": host.value or "",
                "smtp_port": port.value or "587",
                "smtp_user": user.value or "",
                "smtp_password": password.value or "",
                "smtp_use_tls": "1" if use_tls.value else "0",
                "from_address": from_addr.value or "",
            }
        )
        ui.notify("SMTP settings saved on this computer", type="positive")

    ui.button("Save settings", on_click=save, color="primary")


def main() -> None:
    db.init_db()

    @ui.page("/")
    def index() -> None:
        build_app_shell()

    ui.run(
        title="Membership database",
        native=True,
        window_size=(1200, 820),
        reload=False,
    )


if __name__ in {"__main__", "__mp_main__"}:
    main()
