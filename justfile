default:
    @just --list

# 커밋 훅을 켜고 의존성을 설치한다
setup:
    git config core.hooksPath .githooks
    uv sync

run:
    uv run second-brain serve

test *args:
    uv run pytest -q {{args}}

lint:
    uv run ruff check src tests

# 앱의 글자 검색을 로컬 자료로 채점한다
bench *args:
    uv run python search-kit/bench_app.py {{args}}

backup:
    uv run second-brain backup

# 브라우저로 내 지식을 본다
view:
    uv run second-brain view
