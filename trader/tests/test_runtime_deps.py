"""엔진 코드가 import 하는 외부 패키지는 모두 운영 의존성([project].dependencies)에 있어야 한다.

엔진 이미지(dockerfile)는 `--no-dev --no-group ml` 로 만든다. 개발 PC·CI 테스트는 dev·ml 그룹까지 깔려 있어서
운영 의존성에 빠진 패키지를 import 해도 테스트가 통과한다 — 2026-12-01 P5 에서 numpy 가 빠져 운영 엔진이
기동하자마자 ImportError 로 재시작을 반복했다 (상태 신호 없음). 그 재발을 막는다.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "trader"

# import 이름 → 배포 패키지 이름 (다른 것만)
DIST_NAME = {"pydantic_settings": "pydantic-settings", "yaml": "pyyaml"}

# 검증 전용 (ml 그룹) — 엔진 실행 경로가 import 하지 않는 파일에서 함수 안에서만 import 한다 (아래 테스트가 확인)
RESEARCH_ONLY = {"lightgbm": {"research/crypto_ml_model.py"}}


def imported_top_modules() -> dict[str, set[str]]:
    """외부 최상위 모듈 → 그것을 import 하는 파일들 (함수 안 import 포함)."""
    found: dict[str, set[str]] = {}
    for p in SRC.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                if top == "trader" or top in sys.stdlib_module_names:
                    continue
                found.setdefault(top, set()).add(p.relative_to(SRC).as_posix())
    return found


def runtime_dependencies() -> set[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    return {re.split(r"[<>=!~\[; ]", d, maxsplit=1)[0].strip().lower() for d in deps}


def test_every_engine_import_is_a_runtime_dependency() -> None:
    runtime = runtime_dependencies()
    missing = {
        mod: sorted(files)
        for mod, files in imported_top_modules().items()
        if DIST_NAME.get(mod, mod).lower().replace("_", "-") not in runtime
        and not files <= RESEARCH_ONLY.get(mod, set())
    }
    assert not missing, f"운영 의존성에 없는 import (엔진 이미지에서 ImportError): {missing}"


def test_numpy_is_a_runtime_dependency_for_weekly_strategies() -> None:
    assert "numpy" in runtime_dependencies()


def test_research_only_packages_are_imported_lazily_and_not_by_the_engine_path() -> None:
    """lightgbm 같은 검증 전용 패키지는 모듈 맨 위가 아니라 함수 안에서만, 엔진이 import 하지 않는 파일에서만."""
    for mod, files in RESEARCH_ONLY.items():
        for f in files:
            tree = ast.parse((SRC / f).read_text(encoding="utf-8"))
            top = [
                n
                for n in tree.body
                if (isinstance(n, ast.Import) and any(a.name.split(".")[0] == mod for a in n.names))
                or (isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == mod)
            ]
            assert not top, f"{f} 가 {mod} 를 모듈 맨 위에서 import 한다"
            dotted = "trader." + f.removesuffix(".py").replace("/", ".")
            for p in SRC.rglob("*.py"):
                if (
                    p.relative_to(SRC).as_posix().startswith("research/") or p.name == "cli.py"
                ):  # cli 는 research 명령 함수 안에서만
                    continue
                assert dotted not in p.read_text(encoding="utf-8"), (
                    f"{p.name} 가 검증 전용 {dotted} 를 import 한다"
                )
