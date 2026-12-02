"""Whitelisted Copilot tools.

Each submodule is imported on demand by Frappe when a method is called, so this
package deliberately does not import them eagerly.

Tool surface exposed to an agent:

meta.py
    describe_doctype(doctype, include_layout=0)
    search_fields(query, limit=20, doctype=None)
    link_map(doctype)
    export_meta_signature()          # rebuild-diff test

query.py
    validate_sql(sql)
    run_readonly_sql(sql, max_rows=500, timeout_seconds=15)
    explain_query(sql)
    sample_result(sql, limit=10)

reports.py
    report_inventory(ref_doctype=None, report_type=None, include_disabled=0)
    get_report(name)
    run_report(name, filters=None, max_rows=500)
    duplicate_reports(ref_doctype=None, threshold=0.7)

artifacts.py   (create-only, dry_run=1 by default)
    create_query_report(...)
    create_number_card(...)
    create_dashboard_chart(...)
    add_custom_field(...)
    add_property_setter(...)
    create_client_script(...)
    create_server_script(...)
    export_fixture(doctype, name)

agents.py
    copilot_ask(question)
    copilot_create_report(spec_json)
    copilot_create_dashboard(spec_json)
    copilot_create_customization(spec_json)
    copilot_sentinel_check(check_type)
    copilot_pipeline(question)

glossary.py
    glossary_lookup(term, limit=10)
    list_glossary(category=None)

notifications.py
    create_sentinel_alert(alert_type, payload, channels)
    test_notification(alert_type)
    sentinel_scheduled_check()
"""

TOOL_MODULES = ("meta", "query", "reports", "artifacts", "glossary", "agents", "notifications")
