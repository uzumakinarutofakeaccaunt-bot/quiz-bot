from io import BytesIO
from openpyxl import load_workbook

REQUIRED = ["question", "option1", "option2", "option3", "option4", "correct"]


def parse_questions(xlsx_bytes: bytes) -> list[dict]:
    wb = load_workbook(BytesIO(xlsx_bytes), read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()

    if not rows:
        raise ValueError("Файл пустой")

    headers = [str(h).strip().lower() if h is not None else "" for h in rows[0]]
    missing = [c for c in REQUIRED if c not in headers]
    if missing:
        raise ValueError(
            f"Не хватает колонок: {', '.join(missing)}.\n"
            f"Нужны: {', '.join(REQUIRED)}"
        )

    idx = {c: headers.index(c) for c in REQUIRED}
    result: list[dict] = []

    for r, row in enumerate(rows[1:], start=2):
        if row is None or all(v is None for v in row):
            continue
        q = row[idx["question"]]
        if q is None or str(q).strip() == "":
            continue

        opts = [row[idx[f"option{i}"]] for i in range(1, 5)]
        if any(o is None or str(o).strip() == "" for o in opts):
            raise ValueError(f"Строка {r}: не все варианты заполнены")

        try:
            correct = int(row[idx["correct"]])
        except (TypeError, ValueError):
            raise ValueError(f"Строка {r}: correct должен быть числом 1–4")

        if correct not in (1, 2, 3, 4):
            raise ValueError(f"Строка {r}: correct должен быть 1–4, получено {correct}")

        result.append({
            "text": str(q).strip()[:1024],
            "option1": str(opts[0]).strip()[:256],
            "option2": str(opts[1]).strip()[:256],
            "option3": str(opts[2]).strip()[:256],
            "option4": str(opts[3]).strip()[:256],
            "correct": correct,
        })

    if not result:
        raise ValueError("В файле не найдено ни одного вопроса")

    return result
