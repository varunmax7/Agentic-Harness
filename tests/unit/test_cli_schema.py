import json
from pathlib import Path

from typer.testing import CliRunner

from roc.cli import _domain_models, app

runner = CliRunner()


def test_schema_export_writes_at_least_fifteen_schemas(tmp_path: Path) -> None:
    out_dir = tmp_path / "schemas"
    result = runner.invoke(app, ["schema", "export", "--out", str(out_dir)])
    assert result.exit_code == 0, result.output

    written = sorted(p.name for p in out_dir.glob("*.schema.json"))
    assert len(written) >= 15

    expected = sorted(f"{cls.__name__}.schema.json" for cls in _domain_models())
    assert written == expected


def test_each_exported_schema_is_valid_json_schema(tmp_path: Path) -> None:
    out_dir = tmp_path / "schemas"
    runner.invoke(app, ["schema", "export", "--out", str(out_dir)])

    for path in out_dir.glob("*.schema.json"):
        schema = json.loads(path.read_text())
        assert "properties" in schema or "enum" in schema or "$defs" in schema
        assert "title" in schema
