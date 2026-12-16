"""Foreign keys spread over parents: distributions, coverage and rows per parent."""

import sqlite3
from collections import Counter

import pytest

from datafaker.__main__ import main
from datafaker.db.engines import build_sqlite_url, make_engine
from datafaker.db.introspect import Category, ColumnInfo, describe_table
from datafaker.generate.generator import GenerationError, RowGenerator
from datafaker.generate.heuristics import ColumnPlan, suggest
from datafaker.generate.runner import build_generator, insert_rows
from datafaker.generate.strategies import default_params, parse_params

PARENTS = list(range(1, 101))


def fk(unique=False, nullable=False):
    return ColumnInfo(
        name="machine_id",
        type="INTEGER",
        nullable=nullable,
        default=None,
        primary_key=False,
        autoincrement=False,
        unique=unique,
        category=Category.INTEGER,
        foreign_key="machines.id",
    )


def counts(rows=5000, seed=3, parents=PARENTS, unique=False, **params):
    merged = default_params("foreign_key") | params
    gen = RowGenerator(
        [ColumnPlan(fk(unique), "foreign_key", merged)],
        seed=seed,
        fk_values={"machine_id": parents},
    )
    return Counter(r["machine_id"] for r in gen.rows(rows))


def top_share(c, pct=20):
    ordered = sorted(c.values(), reverse=True)
    top = ordered[: max(1, len(PARENTS) * pct // 100)]
    return sum(top) / sum(ordered)


def test_default_is_even_and_keeps_earlier_draws():
    plain = RowGenerator(
        [ColumnPlan(fk(), "foreign_key")], seed=9, fk_values={"machine_id": PARENTS}
    ).rows(50)
    defaults = RowGenerator(
        [ColumnPlan(fk(), "foreign_key", default_params("foreign_key"))],
        seed=9,
        fk_values={"machine_id": PARENTS},
    ).rows(50)
    assert plain == defaults
    assert top_share(counts()) < 0.3


def test_zipf_concentrates_rows_on_a_few_parents():
    c = counts(distribution="zipf", skew=1.2)
    assert top_share(c) > 0.6
    assert top_share(counts(distribution="zipf", skew=2.0)) > top_share(c)


def test_pareto_is_about_80_20():
    shares = [top_share(counts(distribution="pareto", seed=s)) for s in range(5)]
    assert 0.55 < sum(shares) / len(shares) < 0.95


def test_busy_parents_come_from_the_seed_not_the_key_order():
    a = counts(distribution="zipf", seed=1).most_common(1)[0][0]
    b = counts(distribution="zipf", seed=2).most_common(1)[0][0]
    assert counts(distribution="zipf", seed=1).most_common(1)[0][0] == a
    assert {a, b} != {1}


def test_parents_pct_leaves_some_parents_without_rows():
    c = counts(parents_pct=30)
    assert len(c) == 30


def test_min_and_max_per_parent():
    c = counts(rows=1000, distribution="zipf", min_per_parent=3, max_per_parent=40)
    assert len(c) == 100
    assert min(c.values()) >= 3
    assert max(c.values()) <= 40


def test_max_per_parent_too_low_is_explained():
    with pytest.raises(GenerationError, match="max per parent"):
        counts(rows=201, max_per_parent=2)


def test_unique_foreign_key_with_settings_gives_one_row_per_parent():
    c = counts(rows=100, unique=True, distribution="zipf")
    assert set(c.values()) == {1}
    with pytest.raises(GenerationError, match="max per parent"):
        counts(rows=101, unique=True, distribution="zipf")


def test_rows_continue_across_batches():
    merged = default_params("foreign_key") | {"max_per_parent": 5}
    gen = RowGenerator(
        [ColumnPlan(fk(), "foreign_key", merged)], seed=1, fk_values={"machine_id": [1, 2]}
    )
    gen.rows(6)
    gen.rows(4)
    with pytest.raises(GenerationError):
        gen.rows(1)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"skew": "0"}, "Skew"),
        ({"parents_pct": "0"}, "% of parents"),
        ({"parents_pct": "101"}, "% of parents"),
        ({"min_per_parent": "-1"}, "negative"),
        ({"min_per_parent": "5", "max_per_parent": "2"}, "Min rows per parent"),
        ({"distribution": "lognormal"}, "Unknown"),
    ],
)
def test_invalid_settings(raw, message):
    with pytest.raises(ValueError, match=message):
        parse_params("foreign_key", raw)


def _fill(engine, table, rows, **params):
    info = describe_table(engine, table)
    plans = [suggest(c) for c in info.columns]
    for p in plans:
        if p.strategy == "foreign_key":
            p.params = {**p.params, **params}
    gen = build_generator(engine, info, plans, seed=4, locale="en_US")
    return insert_rows(engine, info, gen, rows)


def test_rows_already_in_the_table_count_toward_max(sqlite_db):
    engine = make_engine(build_sqlite_url(sqlite_db))
    _fill(engine, "machines", 5)
    _fill(engine, "readings", 30, max_per_parent=8)
    _fill(engine, "readings", 10, max_per_parent=8)
    with pytest.raises(GenerationError, match="max per parent"):
        _fill(engine, "readings", 1, max_per_parent=8)
    con = sqlite3.connect(sqlite_db)
    per = [n for (n,) in con.execute("SELECT COUNT(*) FROM readings GROUP BY machine_id")]
    con.close()
    assert sorted(per) == [8] * 5


def test_plan_file_sets_rows_per_parent(sqlite_db, tmp_path, capsys):
    url = build_sqlite_url(sqlite_db)
    plan = tmp_path / "plan.toml"
    plan.write_text(
        "seed = 1\n"
        "[tables.readings.columns.machine_id]\n"
        'distribution = "zipf"\nskew = 1.5\nmin_per_parent = 2\n'
    )
    assert main(["fill", "machines", "--url", url, "-n", "10"]) == 0
    assert main(["fill", "readings", "--url", url, "-n", "300", "--plan", str(plan)]) == 0
    assert main(["tables", "readings", "--url", url, "--plan", str(plan)]) == 0
    assert "distribution=zipf" in capsys.readouterr().out
    con = sqlite3.connect(sqlite_db)
    per = sorted(n for (n,) in con.execute("SELECT COUNT(*) FROM readings GROUP BY machine_id"))
    con.close()
    assert len(per) == 10 and per[0] >= 2 and per[-1] > 60
