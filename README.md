# second-brain

여러 AI(Claude Code, Claude 앱, Codex 등)가 같은 메모와 할 일을 읽고 쓰는 개인용 메모리 서버입니다.
Python, FastMCP, SQLite로 만들었고 혼자 쓰는 것을 전제로 합니다.

> **age 푸는 키를 비밀번호 관리자에도 보관하세요.** 키를 잃으면 백업을 열 수 없습니다.

## 구조

```
AI 앱 → /mcp → 토큰 확인 → MCP 도구 → 저장/검색 → SQLite 파일 하나
```

| 파일 | 하는 일 |
|---|---|
| `server.py` | 시작점, `/mcp`와 `/healthz` |
| `auth.py` | 기기별 토큰과 권한 |
| `tools.py` | MCP 도구. 기능 없이 부르기만 하는 얇은 층 |
| `storage.py` | 저장, 수정, 변경 기록, 되돌리기 |
| `search.py`, `text.py` | 글자 검색, 글자를 조각으로 자르는 규칙 |
| `terms.py`, `terms.yaml` | 용어 사전 (kubernetes = k8s = 쿠버) |
| `backup.py` | 암호화 백업과 복원 |
| `cli.py` | 사용자가 쓰는 명령 |

핵심 기능은 MCP를 모릅니다. 새 연동은 서버를 고치지 않고 토큰을 받아 밖에서 접속합니다.

- 모든 쓰기는 함수 하나를 지나고 원문, 색인, 변경 기록이 한 트랜잭션에 저장됩니다.
- 수정할 때 버전을 확인해서 다른 AI가 쓴 내용을 덮어쓰지 않습니다.
- 페이지 종류, 속성, 연결 이름은 DB를 고치지 않고 자유롭게 추가합니다.
- 민감 표시를 한 메모는 허용한 기기만 볼 수 있고, 하위 항목까지 적용됩니다. 다른 기기에는 있다는 사실도 보이지 않습니다.
- 메모마다 출처(나, AI, 외부)가 붙고, 섞이면 가장 조심해야 할 출처를 표시합니다.

## 시작하기

필요한 것: `uv`, `just`, `age`, `gitleaks`

```bash
just setup
mkdir -p -m 700 ~/.local/share/second-brain
age-keygen -o ~/second-brain-age-key.txt      # 공개키(age1...)가 출력됩니다
echo "SB_AGE_RECIPIENT=age1..." >> ~/.local/share/second-brain/.env
chmod 600 ~/.local/share/second-brain/.env
just run
```

DB, 백업, `.env`는 레포 밖 `~/.local/share/second-brain/`에 있습니다. `SB_DATA_DIR`로 바꿀 수 있습니다.

## 명령

```bash
uv run second-brain token create "맥 Claude Code" --scope write   # 원문은 한 번만 보입니다
uv run second-brain token list
uv run second-brain token revoke <id>
uv run second-brain history [항목 id]
uv run second-brain undo <변경 번호>
uv run second-brain protect <항목 id>        # AI는 제안만 할 수 있게 됩니다
uv run second-brain sensitive <항목 id>      # 허용한 기기만 봅니다. AI도 표시할 수 있지만 풀지는 못합니다
uv run second-brain unsensitive <항목 id>
uv run second-brain token sensitive <토큰 id> on   # 이 기기에 민감 읽기를 허용
uv run second-brain proposals
uv run second-brain approve <제안 번호>
uv run second-brain term list                # AI가 제안한 같은 뜻의 말
uv run second-brain term approve <번호>
uv run second-brain term add 모임방 회의실
uv run second-brain backup
uv run second-brain restore <파일> --key <age 키 파일>
```

서버가 켜져 있으면 하루 한 번 백업합니다. 복원은 빈 데이터 폴더에만 되고, 복원하면 모든 토큰이 폐기됩니다.

## 개발

```bash
just test    # 테스트
just lint
just bench   # 로컬 채점 자료로 글자 검색 채점, -v를 붙이면 놓친 질문을 보여줌
```

`terms.yaml`에는 일반 기술 용어만 둡니다. 직접 추가한 용어는 DB에만 저장됩니다.

검색 방식을 비교한 실험 결과는 [search-kit/RESULTS.md](search-kit/RESULTS.md)에, 보안 원칙과 한계는
[SECURITY.md](SECURITY.md)에 있습니다. 채점에 쓴 메모와 질문은 레포에 없습니다. `SB_BENCH_DIR` 폴더에서 읽습니다.
