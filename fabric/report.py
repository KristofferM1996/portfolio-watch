"""The data model and the report page, as the definitions that Fabric takes."""

SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item"
TABLES = {
    "Check": ("checks", {"check_id": "string", "project": "string", "check_type": "string"}),
    "Day": ("days", {"check_id": "string", "date": "dateTime", "measured": "int64", "ok": "int64"}),
    "Incident": (
        "incidents",
        {
            "check_id": "string",
            "failure_type": "string",
            "status": "string",
            "opened_date": "dateTime",
            "opened_at": "dateTime",
            "fixed_at": "dateTime",
            "hours_to_fix": "double",
        },
    ),
    "Date": ("dates", {"date": "dateTime", "month": "string"}),
}
MEASURES = {
    "Day": {
        "Uptime": ("DIVIDE(SUM(Day[ok]), SUM(Day[measured]))", "0.0%"),
        "Days measured": ("CALCULATE(DISTINCTCOUNT(Day[date]), Day[measured] = 1)", "0"),
    },
    "Incident": {
        "Failures": ("COUNTROWS(Incident) + 0", "0"),
        "Open now": ('CALCULATE(COUNTROWS(Incident), Incident[status] = "Open") + 0', "0"),
        "Time to fix": (
            "VAR hours = AVERAGE(Incident[hours_to_fix]) "
            'RETURN IF(ISBLANK(hours), "None yet", FORMAT(hours, "0") '
            '& IF(ROUND(hours, 0) = 1, " hour", " hours"))',
            "",
        ),
    },
}
FORMATS = {"date": "yyyy-mm-dd", "opened_date": "yyyy-mm-dd", "hours_to_fix": "0"}
RELATIONS = [
    ("Day", "check_id", "Check", "check_id"),
    ("Day", "date", "Date", "date"),
    ("Incident", "check_id", "Check", "check_id"),
    ("Incident", "opened_date", "Date", "date"),
]


def model_parts(endpoint: str, endpoint_id: str) -> dict:
    tables = []
    for name, (source, columns) in TABLES.items():
        tables.append(
            {
                "name": name,
                "columns": [
                    {"name": c, "dataType": t, "sourceColumn": c, "summarizeBy": "none"}
                    | ({"formatString": FORMATS[c]} if c in FORMATS else {})
                    for c, t in columns.items()
                ],
                "measures": [
                    {"name": m, "expression": dax, "formatString": style}
                    for m, (dax, style) in MEASURES.get(name, {}).items()
                ],
                "partitions": [
                    {
                        "name": name,
                        "mode": "directLake",
                        "source": {
                            "type": "entity",
                            "entityName": source,
                            "schemaName": "dbo",
                            "expressionSource": "Lakehouse",
                        },
                    }
                ],
            }
        )
    model = {
        "compatibilityLevel": 1604,
        "model": {
            "culture": "en-US",
            "defaultPowerBIDataSourceVersion": "powerBI_V3",
            "expressions": [
                {
                    "name": "Lakehouse",
                    "kind": "m",
                    "expression": f'let db = Sql.Database("{endpoint}", "{endpoint_id}") in db',
                }
            ],
            "tables": tables,
            "relationships": [
                {
                    "name": f"{a}_{b}",
                    "fromTable": a,
                    "fromColumn": column,
                    "toTable": b,
                    "toColumn": key,
                }
                for a, column, b, key in RELATIONS
            ],
        },
    }
    return {"definition.pbism": {"version": "4.0", "settings": {}}, "model.bim": model}


NAMES = {
    "check_id": "Check",
    "check_type": "Type",
    "failure_type": "Failure",
    "opened_date": "Found",
    "status": "Status",
    "hours_to_fix": "Hours to fix",
}


def _field(table: str, name: str) -> dict:
    kind = "Measure" if name in MEASURES.get(table, {}) else "Column"
    return {
        "field": {kind: {"Expression": {"SourceRef": {"Entity": table}}, "Property": name}},
        "queryRef": f"{table}.{name}",
        "nativeQueryRef": name,
        "displayName": NAMES.get(name, name),
    }


INK, MUTED, LINE, PAPER, BLUE = "#16243A", "#5A6B80", "#D5DDE6", "#F4F7FA", "#2563B8"


def _value(value: bool | int | str) -> dict:
    """Power BI wants every setting written as a small expression."""
    if isinstance(value, str) and value.startswith("#"):
        return {"solid": {"color": {"expr": {"Literal": {"Value": f"'{value}'"}}}}}
    text = {True: "true", False: "false"}[value] if isinstance(value, bool) else None
    text = text or (f"'{value}'" if isinstance(value, str) else f"{value}D")
    return {"expr": {"Literal": {"Value": text}}}


def _settings(**groups: dict) -> dict:
    return {
        group: [{"properties": {name: _value(v) for name, v in values.items()}}]
        for group, values in groups.items()
    }


STYLE = {
    "card": _settings(categoryLabels={"show": False}, labels={"color": INK, "fontSize": 26}),
    "tableEx": _settings(
        columnHeaders={"fontColor": MUTED, "backColor": "#FFFFFF", "bold": True, "fontSize": 10},
        values={
            "fontColorPrimary": INK,
            "fontColorSecondary": INK,
            "backColorPrimary": "#FFFFFF",
            "backColorSecondary": PAPER,
            "fontSize": 10,
        },
        grid={"gridHorizontal": False, "gridVertical": False, "rowPadding": 3},
        total={"totals": False},
    ),
    "clusteredBarChart": _settings(
        dataPoint={"fill": BLUE},
        labels={"show": True, "color": INK, "fontSize": 10},
        valueAxis={"show": False, "gridlineShow": False},
        categoryAxis={"showAxisTitle": False, "labelColor": INK, "fontSize": 10},
    ),
    "clusteredColumnChart": _settings(
        dataPoint={"fill": BLUE},
        valueAxis={
            "start": 0,
            "end": 1,
            "showAxisTitle": False,
            "gridlineColor": LINE,
            "labelColor": MUTED,
        },
        categoryAxis={"showAxisTitle": False, "labelColor": MUTED},
    ),
}


def _container(name: str, place: tuple, visual: dict) -> dict:
    x, y, width, height = place
    return {
        "$schema": f"{SCHEMA}/report/definition/visualContainer/2.0.0/schema.json",
        "name": name,
        "position": {"x": x, "y": y, "z": 0, "width": width, "height": height, "tabOrder": 0},
        "visual": visual,
    }


def _heading(demo: bool) -> dict:
    """A dark band across the page. Demo data says so here, in the largest text on the page."""
    note, colour = "Measured once a day", "#9FB4CC"
    if demo:
        note, colour = "DEMO DATA. Made-up projects, nothing here was measured.", "#FFC857"
    runs = [
        {
            "value": "\u00a0\u00a0Portfolio Watch\u00a0\u00a0\u00a0\u00a0",
            "textStyle": {"fontSize": "20pt", "fontWeight": "bold", "color": "#FFFFFF"},
        },
        {
            "value": note,
            "textStyle": {"fontSize": "16pt", "fontWeight": "bold", "color": colour},
        },
    ]
    visual = {
        "visualType": "textbox",
        "objects": {"general": [{"properties": {"paragraphs": [{"textRuns": runs}]}}]},
        "visualContainerObjects": _settings(
            background={"show": True, "color": INK, "transparency": 0}
        ),
    }
    return _container("heading", (0, 0, 1280, 56), visual)


def _visual(name, kind, place, title, roles, biggest_first=None) -> dict:
    query = {
        "queryState": {
            role: {"projections": [_field(*f) for f in found]} for role, found in roles.items()
        }
    }
    if biggest_first:
        field = _field(*biggest_first)["field"]
        query["sortDefinition"] = {"sort": [{"field": field, "direction": "Descending"}]}
    frame = _settings(
        title={"show": True, "text": title, "bold": True, "fontColor": MUTED, "fontSize": 11},
        background={"show": True, "color": "#FFFFFF", "transparency": 0},
        border={"show": True, "color": LINE, "radius": 8},
    )
    visual = {
        "visualType": kind,
        "query": query,
        "objects": STYLE[kind],
        "visualContainerObjects": frame,
    }
    return _container(name, place, visual)


def visuals(demo: bool = False) -> list[dict]:
    uptime, days = ("Day", "Uptime"), ("Day", "Days measured")
    failures = ("Incident", "Failures")
    cards = [
        ("uptime", "Uptime", uptime),
        ("days", "Days measured", days),
        ("failures", "Failures", failures),
        ("open", "Open now", ("Incident", "Open now")),
        ("fix", "Average time to fix", ("Incident", "Time to fix")),
    ]
    incident = ("check_id", "failure_type", "opened_date", "status", "hours_to_fix")
    return [
        _heading(demo),
        *(
            _visual(name, "card", (16 + 251 * n, 68, 243, 94), title, {"Values": [field]})
            for n, (name, title, field) in enumerate(cards)
        ),
        _visual(
            "uptime_by_check",
            "tableEx",
            (16, 172, 494, 536),
            "Uptime per check",
            {"Values": [("Check", "check_id"), ("Check", "check_type"), uptime, days]},
        ),
        _visual(
            "uptime_by_day",
            "clusteredColumnChart",
            (518, 172, 745, 158),
            "Share of checks that were OK, per day",
            {"Category": [("Date", "date")], "Y": [uptime]},
        ),
        _visual(
            "failure_types",
            "clusteredBarChart",
            (518, 338, 745, 138),
            "Most common failures",
            {"Category": [("Incident", "failure_type")], "Y": [failures]},
            biggest_first=failures,
        ),
        _visual(
            "incidents",
            "tableEx",
            (518, 484, 745, 224),
            "Every failure and the time to fix it",
            {"Values": [("Incident", name) for name in incident]},
            biggest_first=("Incident", "opened_date"),
        ),
    ]


def report_parts(model_id: str, demo: bool = False) -> dict:
    page = "definition/pages/overview"
    parts = {
        "definition.pbir": {
            "$schema": f"{SCHEMA}/report/definitionProperties/2.0.0/schema.json",
            "version": "4.0",
            "datasetReference": {
                "byConnection": {"connectionString": f"semanticmodelid={model_id}"}
            },
        },
        "definition/version.json": {
            "$schema": f"{SCHEMA}/report/definition/versionMetadata/1.0.0/schema.json",
            "version": "2.0.0",
        },
        "definition/report.json": {
            "$schema": f"{SCHEMA}/report/definition/report/3.1.0/schema.json",
            "themeCollection": {},
        },
        "definition/pages/pages.json": {
            "$schema": f"{SCHEMA}/report/definition/pagesMetadata/1.0.0/schema.json",
            "pageOrder": ["overview"],
            "activePageName": "overview",
        },
        f"{page}/page.json": {
            "$schema": f"{SCHEMA}/report/definition/page/2.0.0/schema.json",
            "name": "overview",
            "displayName": "Portfolio Watch",
            "displayOption": "FitToPage",
            "width": 1280,
            "height": 720,
            "objects": _settings(background={"color": PAPER, "transparency": 0}),
        },
    }
    return parts | {f"{page}/visuals/{v['name']}/visual.json": v for v in visuals(demo)}
