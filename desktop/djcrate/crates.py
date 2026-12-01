import json
import math
import sqlite3
from contextlib import closing
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import library

router = APIRouter(prefix="/api/library/crates", tags=["smart-crates"])

FIELDS = {
    "genre": "genre_normalized",
    "bpm": "bpm",
    "energy": "energy_score",
    "camelot_key": "camelot_key",
    "lufs": "lufs_integrated",
}
COMPARISONS = {"eq": "=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


class CrateCreate(BaseModel):
    name: str
    color: str = "#10B981"
    rules: dict[str, Any]


def compile_rules(rules: dict) -> tuple[str, list[Any]]:
    conditions = rules.get("conditions")
    operator = str(rules.get("operator", "AND")).upper()
    if not isinstance(conditions, list) or not conditions or operator not in {"AND", "OR"}:
        raise ValueError("A Smart Crate precisa de condições e operador AND ou OR.")

    fragments: list[str] = []
    values: list[Any] = []
    for condition in conditions:
        if not isinstance(condition, dict) or condition.get("field") not in FIELDS:
            raise ValueError("Campo de condição inválido.")
        field = FIELDS[condition["field"]]
        sql_field = f"{field} COLLATE NOCASE" if condition["field"] in {"genre", "camelot_key"} else field
        op = str(condition.get("op", "eq")).lower()
        value = condition.get("value")
        if op == "in":
            if not isinstance(value, list) or not value or len(value) > 50 or not all(_valid_value(field, item) for item in value):
                raise ValueError("A condição IN precisa de 1 a 50 valores.")
            fragments.append(f"{sql_field} IN ({','.join('?' for _ in value)})")
            values.extend(value)
        elif op == "between":
            if field in {"genre_normalized", "camelot_key"} or not isinstance(value, list) or len(value) != 2:
                raise ValueError("A condição BETWEEN precisa de dois valores.")
            low, high = value
            if not _valid_value(field, low) or not _valid_value(field, high) or float(low) > float(high):
                raise ValueError("Intervalo inválido.")
            fragments.append(f"{field} BETWEEN ? AND ?")
            values.extend([low, high])
        elif op in COMPARISONS:
            if field in {"genre_normalized", "camelot_key"} and op != "eq":
                raise ValueError("Gênero e tonalidade aceitam apenas igualdade ou IN.")
            if not _valid_value(field, value):
                raise ValueError(f"Valor inválido para {condition['field']}.")
            fragments.append(f"{sql_field} {COMPARISONS[op]} ?")
            values.append(value)
        else:
            raise ValueError("Operador de condição inválido.")

    return "(" + f" {operator} ".join(fragments) + ")", values


def _valid_value(field: str, value: Any) -> bool:
    if field in {"genre_normalized", "camelot_key"}:
        return isinstance(value, str) and 0 < len(value.strip()) <= 80
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


def _row_dict(row: sqlite3.Row, count: int) -> dict:
    return {
        "id": row["id"], "name": row["name"], "color": row["color"],
        "rules": json.loads(row["rules_json"]), "count": count, "created_at": row["created_at"],
    }


@router.get("")
def list_crates():
    with closing(library.connect()) as conn:
        rows = conn.execute("SELECT * FROM smart_crates ORDER BY name COLLATE NOCASE").fetchall()
        result = []
        for row in rows:
            clause, values = compile_rules(json.loads(row["rules_json"]))
            count = conn.execute(f"SELECT COUNT(*) FROM tracks WHERE {clause}", values).fetchone()[0]
            result.append(_row_dict(row, count))
    return result


@router.post("")
def create_crate(payload: CrateCreate):
    name = payload.name.strip()
    color = payload.color.strip()
    if not name or len(name) > 80:
        raise HTTPException(status_code=422, detail="O nome deve ter de 1 a 80 caracteres.")
    if len(color) != 7 or not color.startswith("#") or any(c not in "0123456789abcdefABCDEF" for c in color[1:]):
        raise HTTPException(status_code=422, detail="Cor hexadecimal inválida.")
    try:
        compile_rules(payload.rules)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        with closing(library.connect()) as conn:
            cursor = conn.execute(
                "INSERT INTO smart_crates(name,color,rules_json) VALUES (?,?,?)",
                (name, color, json.dumps(payload.rules, ensure_ascii=False)),
            )
            conn.commit()
            crate_id = cursor.lastrowid
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Já existe uma Smart Crate com esse nome.") from exc
    return {"id": crate_id, "name": name, "color": color, "rules": payload.rules, "count": 0}


@router.delete("/{crate_id}")
def delete_crate(crate_id: int):
    with closing(library.connect()) as conn:
        cursor = conn.execute("DELETE FROM smart_crates WHERE id=?", (crate_id,))
        conn.commit()
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Smart Crate não encontrada.")
    return {"status": "deleted"}
