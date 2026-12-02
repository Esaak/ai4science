"""figure_examples_mcp — MCP-инструмент проверки примеров на рисунке статьи.

Один инструмент: `figure_examples` читает paired_errors.csv (колонки geometry_id,
scene_name, e_DL, e_Gaussian, d) и возвращает два крайних примера для подписи к
рисунку — максимум и минимум разности e_Gaussian − e_DL в метрах. Крайние примеры
отбираются по столбцу d — по тому же правилу, по которому строится рисунок. Для
каждого: ID планировки, обе ошибки, разность и модель с меньшей ошибкой. При
равенстве разностей выбирается меньший ID.

Перед расчётом CSV проверяется: обязательные столбцы, целочисленность и
уникальность geometry_id после приведения к числу, конечность чисел,
неотрицательность ошибок и согласованность d с e_Gaussian − e_DL. Согласованность
проверяется в каждой строке отдельно и точно, в Decimal: допуск складывается из
половины последнего разряда трёх чисел этой строки, то есть из точности их записи
в файле. Внешний допуск не принимается — он выводится из самих данных.

Проверка без агента:  python figure_examples_mcp.py --selftest
Вызов из командной строки: python figure_examples_mcp.py --check paired_errors.csv
Код возврата --check: 0 — данные в порядке, 1 — данные не прошли проверку.
"""
from __future__ import annotations

import csv
import inspect
import json
import sys
import tempfile
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

try:                       # пакет mcp 1.x
    from mcp.server.fastmcp import FastMCP
except ImportError:
    try:                   # пакет mcp 2.x
        from mcp.server.mcpserver import MCPServer as FastMCP
    except ImportError:    # без пакета mcp работают режимы --selftest и --check
        class FastMCP:     # type: ignore[no-redef]
            def __init__(self, name: str) -> None:
                self.name = name

            def tool(self):
                return lambda f: f

            def run(self) -> None:
                sys.exit("нет пакета mcp: запускайте интерпретатором из окружения учебного агента")

if sys.platform == "win32":  # протокол MCP — UTF-8
    for _stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass

mcp = FastMCP("figure-examples")

REQUIRED_COLUMNS = ("geometry_id", "scene_name", "e_DL", "e_Gaussian", "d")
NUMERIC_COLUMNS = ("e_DL", "e_Gaussian", "d")



class CsvProblem(ValueError):
    """CSV не прошёл проверку; problems — все найденные нарушения."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _parse_decimal(text: str) -> Decimal | None:
    """Число из записи в CSV; None, если запись не число или не конечно."""
    t = text.strip()
    if not t:
        return None
    try:
        value = Decimal(t)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _half_ulp(value: Decimal) -> Decimal:
    """Половина последнего разряда записи: точность, с которой число записано.

    1.000 → 0.0005, 1.5 → 0.05, 1e3 → 500.
    """
    return Decimal(5).scaleb(value.as_tuple().exponent - 1)


def _parse_id(text: str) -> int | None:
    """ID планировки как целое число; None, если запись не число или не целое.

    «150» и «150.0» дают одно и то же число 150 — на нём и проверяется уникальность.
    """
    value = _parse_decimal(text)
    if value is None or value != value.to_integral_value():
        return None
    return int(value)


def _better_model(e_dl: Decimal, e_gaussian: Decimal) -> str:
    if e_dl < e_gaussian:
        return "DL"
    if e_gaussian < e_dl:
        return "Gaussian"
    return "tie"


def _extreme(records: list[dict], want_max: bool) -> dict:
    """Крайний пример по d — тому же правилу, что рисунок; равенство → меньший ID."""
    target = (max if want_max else min)(rec["d"] for rec in records)
    tied = [rec for rec in records if rec["d"] == target]
    rec = min(tied, key=lambda r: r["geometry_id"])
    return {
        "geometry_id": rec["geometry_id"],
        "scene_name": rec["scene_name"],
        "e_DL": float(rec["e_DL"]),
        "e_Gaussian": float(rec["e_Gaussian"]),
        "diff": float(rec["diff"]),
        "better_model": _better_model(rec["e_DL"], rec["e_Gaussian"]),
        "better_error": float(min(rec["e_DL"], rec["e_Gaussian"])),
    }


def analyse_csv(path: Path) -> dict:
    """Проверить CSV и вернуть крайние примеры по разности e_Gaussian − e_DL."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            columns = reader.fieldnames or []
            missing = [c for c in REQUIRED_COLUMNS if c not in columns]
            if missing:
                raise CsvProblem([f"нет обязательных столбцов: {', '.join(missing)}"])
            rows = list(reader)
    except FileNotFoundError:
        raise CsvProblem([f"нет файла {path}"]) from None

    if not rows:
        raise CsvProblem(["файл не содержит строк данных"])

    problems: list[str] = []
    records: list[dict] = []
    seen: dict[int, int] = {}

    for lineno, row in enumerate(rows, start=2):
        raw_id = (row.get("geometry_id") or "").strip()
        if not raw_id:
            problems.append(f"строка {lineno}: пустой geometry_id")
            continue
        geometry_id = _parse_id(raw_id)
        if geometry_id is None:
            problems.append(
                f"строка {lineno}: geometry_id = {raw_id!r} — не целое число"
            )
            continue
        if geometry_id in seen:
            problems.append(
                f"строка {lineno}: повтор geometry_id {geometry_id} после приведения "
                f"к числу (первый раз в строке {seen[geometry_id]})"
            )
            continue
        seen[geometry_id] = lineno

        raw = {col: (row.get(col) or "").strip() for col in NUMERIC_COLUMNS}
        values: dict[str, Decimal] = {}
        ok = True
        for col in NUMERIC_COLUMNS:
            value = _parse_decimal(raw[col])
            if value is None:
                problems.append(f"строка {lineno}: {col} = {raw[col]!r} — не конечное число")
                ok = False
                continue
            values[col] = value
        if not ok:
            continue

        for col in ("e_DL", "e_Gaussian"):
            if values[col] < 0:
                problems.append(
                    f"строка {lineno}: {col} = {values[col]} < 0 — ошибка не может быть отрицательной"
                )
                ok = False
        if not ok:
            continue

        # согласованность d с разностью — по точности записи трёх чисел этой строки
        with localcontext() as ctx:
            ctx.prec = 60
            diff = values["e_Gaussian"] - values["e_DL"]
            tolerance = (
                _half_ulp(values["d"])
                + _half_ulp(values["e_Gaussian"])
                + _half_ulp(values["e_DL"])
            )
            if abs(values["d"] - diff) > tolerance:
                problems.append(
                    f"строка {lineno}: d = {values['d']} не согласован с "
                    f"e_Gaussian − e_DL = {diff} (допуск {tolerance} по точности записи)"
                )
                continue

        records.append(
            {
                "geometry_id": geometry_id,
                "scene_name": (row.get("scene_name") or "").strip(),
                "e_DL": values["e_DL"],
                "e_Gaussian": values["e_Gaussian"],
                "d": values["d"],
                "diff": diff,
            }
        )

    if problems:
        raise CsvProblem(problems)

    return {
        "file": str(path),
        "rows": len(records),
        "difference": "e_Gaussian - e_DL, м",
        "selection": "крайние значения d, как на рисунке",
        "max": _extreme(records, want_max=True),
        "min": _extreme(records, want_max=False),
    }


@mcp.tool()
def figure_examples(path: str) -> str:
    """Найти два крайних примера планировок для рисунка статьи по paired_errors.csv:
    максимум и минимум разности e_Gaussian − e_DL в метрах, отобранные по столбцу d —
    по тому же правилу, что рисунок. Для каждого вернуть ID планировки, обе ошибки,
    разность и модель с меньшей ошибкой; при равенстве разностей выбирается меньший ID.
    Вызывать при проверке подписи к рисунку и утверждений вида «Gaussian лучше DL на … м».

    path — путь к CSV с колонками geometry_id, scene_name, e_DL, e_Gaussian, d.
    Согласованность d с e_Gaussian − e_DL проверяется в каждой строке отдельно, точно
    (Decimal), по точности записи трёх чисел этой строки; внешний допуск не принимается.
    Возвращает JSON: rows, max и min {geometry_id, scene_name, e_DL, e_Gaussian, diff,
    better_model, better_error}; при нарушении проверок — error и problems.
    Только чтение, файл не меняется.
    """
    try:
        result = analyse_csv(Path(path).expanduser())
    except CsvProblem as exc:
        return json.dumps(
            {"file": path, "error": "CSV не прошёл проверку", "problems": exc.problems},
            ensure_ascii=False,
            indent=1,
        )
    return json.dumps(result, ensure_ascii=False, indent=1)


def selftest() -> None:
    assert "tolerance" not in inspect.signature(figure_examples).parameters, (
        "внешний аргумент tolerance должен быть убран"
    )
    assert "tolerance" not in inspect.signature(analyse_csv).parameters

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        good = root / "good.csv"
        good.write_text(
            "geometry_id,scene_name,e_DL,e_Gaussian,d\n"
            "7,a.npz,1.000,2.000,1.000\n"
            "3,b.npz,5.000,1.000,-4.000\n"
            "9,c.npz,2.000,3.000,1.000\n",
            encoding="utf-8",
        )
        res = analyse_csv(good)
        assert res["rows"] == 3, res
        assert res["max"]["geometry_id"] == 7, res["max"]          # равенство 1.000 → меньший ID
        assert res["max"]["diff"] == 1.0, res["max"]
        assert res["max"]["better_model"] == "DL", res["max"]
        assert res["min"]["geometry_id"] == 3, res["min"]
        assert res["min"]["diff"] == -4.0, res["min"]
        assert res["min"]["better_model"] == "Gaussian", res["min"]

        # отбор идёт по d, а не по пересчитанной разности
        by_d = root / "by_d.csv"
        by_d.write_text(
            "geometry_id,scene_name,e_DL,e_Gaussian,d\n"
            "1,a.npz,1.000,2.000,1.000\n"
            "2,b.npz,1.000,1.500,0.500\n",
            encoding="utf-8",
        )
        assert analyse_csv(by_d)["max"]["geometry_id"] == 1

        # округление CSV учтено: 1.0015 − 1.000 = 0.0015 при d = 0.001
        rounded = root / "rounded.csv"
        rounded.write_text(
            "geometry_id,scene_name,e_DL,e_Gaussian,d\n"
            "1,r.npz,1.000,1.0015,0.001\n",
            encoding="utf-8",
        )
        assert analyse_csv(rounded)["max"]["geometry_id"] == 1

        # точность берётся по строке: грубая запись d прощает грубую разность
        coarse = root / "coarse.csv"
        coarse.write_text(
            "geometry_id,scene_name,e_DL,e_Gaussian,d\n"
            "1,c.npz,1.0,2.0,1.000\n",
            encoding="utf-8",
        )
        assert analyse_csv(coarse)["rows"] == 1

        # ID: целое после приведения к числу, уникальное после приведения
        integral = root / "integral.csv"
        integral.write_text(
            "geometry_id,scene_name,e_DL,e_Gaussian,d\n"
            "150.0,a.npz,1.000,2.000,1.000\n",
            encoding="utf-8",
        )
        assert analyse_csv(integral)["max"]["geometry_id"] == 150

        broken = {
            "no_column.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian\n1,a,1,2\n",
                "нет обязательных столбцов",
            ),
            "dup.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\n1,a,1,2,1\n1,b,2,3,1\n",
                "повтор geometry_id",
            ),
            "dup_numeric.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\n150,a,1.000,2.000,1.000\n"
                "150.0,b,2.000,3.000,1.000\n",
                "повтор geometry_id",
            ),
            "float_id.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\n1.5,a,1.000,2.000,1.000\n",
                "не целое число",
            ),
            "text_id.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\nabc,a,1.000,2.000,1.000\n",
                "не целое число",
            ),
            "nan.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\n1,a,1,nan,1\n",
                "не конечное число",
            ),
            "negative.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\n1,a,-1,2,3\n",
                "не может быть отрицательной",
            ),
            "bad_d.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\n1,a,1.000,2.000,5.000\n",
                "не согласован",
            ),
            "bad_d_fine.csv": (
                "geometry_id,scene_name,e_DL,e_Gaussian,d\n1,a,1.000,2.000,1.500\n",
                "не согласован",
            ),
        }
        for name, (text, fragment) in broken.items():
            path = root / name
            path.write_text(text, encoding="utf-8")
            try:
                analyse_csv(path)
            except CsvProblem as exc:
                assert any(fragment in msg for msg in exc.problems), (name, exc.problems)
            else:
                raise AssertionError(f"{name}: испорченная строка принята")

        # CLI: ошибка данных — ненулевой код возврата, MCP — объяснение
        import subprocess

        bad = root / "bad_d.csv"
        cli = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--check", str(bad)],
            capture_output=True,
            text=True,
        )
        assert cli.returncode != 0, cli
        assert "не прошёл проверку" in cli.stdout, cli.stdout
        ok = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--check", str(good)],
            capture_output=True,
            text=True,
        )
        assert ok.returncode == 0, ok
        assert json.loads(ok.stdout)["max"]["geometry_id"] == 7, ok.stdout

    print("figure_examples: проверки пройдены; max =", json.dumps(res["max"], ensure_ascii=False))


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        selftest()
        return 0
    if "--check" in argv:          # тот же инструмент из командной строки: --check <файл>
        index = argv.index("--check")
        if index + 1 >= len(argv):
            print(
                "использование: figure_examples_mcp.py --check <paired_errors.csv>",
                file=sys.stderr,
            )
            return 2
        try:
            result = analyse_csv(Path(argv[index + 1]).expanduser())
        except CsvProblem as exc:
            print(
                json.dumps(
                    {
                        "file": argv[index + 1],
                        "error": "CSV не прошёл проверку",
                        "problems": exc.problems,
                    },
                    ensure_ascii=False,
                    indent=1,
                )
            )
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    mcp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
