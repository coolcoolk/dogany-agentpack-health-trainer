# design data -- files/program/, install completion, ownership

Read when: session-open printed `install=incomplete:N` / an `INSTALL-GAP` block, a
`files/program/` file is missing, or the edit touches prep / gym-layout /
program-history. Audit: docs/skill-compaction/workout-program.md.

## 설치 완결 -- fresh mint is not finished (2026-09-12)

Installer copies files + writes the ledger only (`kind=pack` has no post-install
hook). The five items below are filled by nobody else, and missing them raises no
error. session-open checks all at session birth: prints `install=complete` or
`install=incomplete:N` + one `INSTALL-GAP` block per item (what / silent damage /
how to fill). Seen it -> do NOT cover with an invented prescription; tell user in
one sentence setup has one step left, fill the items with them.

| missing | silent damage | who fills |
|---|---|---|
| pack taxonomy seed (11 tables) | weights leave the lattice, empty-bar ramp vanishes; `ax-project` now refuses exit 3 | `python3 service/health/health_taxonomy_seed.py --db database/kit_life.db --apply` (idempotent). `--check` alone: exit 0 done / 3 not |
| `files/program/program.yaml` | no session opens (session-open exit 1) | program-plan (next move + sentence) + program-init (write). model carries sentences + answers; CLI writes. contract: reference/program-init.md |
| `files/program/prep.yaml` | prep + cooldown vanish whole (rx-calc prep block is optional enrichment) | first build: program-plan `done` writes it from the sessions' mat-prep / cooldown slots when none exists. later edits: this skill, schema = `service/health/sot/prep.TEMPLATE.yaml` (schema ONLY -- copying it ships the example drills as a real prescription). verify `rx-calc --validate-prep` |
| `files/program/stretch-matrix.md` | drill cues have no source; a drill declaring a cue closes `--validate-prep` with PREP-CUE-SOURCE-MISSING | this skill, from `sot/stretch-matrix.TEMPLATE.md`. injury-profile part = user's measurements, ask |
| `files/program/gym-layout.md` | route axis off (`program-rebalance --order` cannot measure zone hops; prints WARN) | this skill, placement consult. `cp service/health/sot/gym-layout.TEMPLATE.md files/program/gym-layout.md` is safe (empty = axis OFF, no guessing) |
| `session_type` rotation rows | birth tag fails (`tag=failed`), session labelled by muscle not rotation code | program-init, SAME call that writes program.yaml, derived from its `rotation:`. card present + rows empty -> `program-init sync` |

## missing file = not built yet, never "error"

No install lane writes `files/program/` -- boundary, not defect (never `cp -f` someone
else's prescription over the user's program). Templates ship in
`service/health/sot/` (pack-owned, read-only); data never ships. Do not mix the two.

| file | off when absent | do |
|---|---|---|
| program.yaml | whole prescription | build via program-plan (reference/build-flow.md). no template, ever |
| prep.yaml | prep / cooldown (morning card + live) | see table above. never copy the template as data |
| gym-layout.md | route axis only | copy empty template, ask the user for zones |
| stretch-matrix.md | prose rationale only (code never reads it) | start from template; injury profile only from user ledger |
| program-history.json | rationale sidecar | created on first change |

## 프렙 ownership (C4 2026-07-31; SoT 2026-08-21)

- 오너의 “준비운동에 넣어줘”는 그 추가의 승인이다. 같은 턴에 `service/health/program-plan prep-add --json '{"session":"상체A","name":"매달리기","sets":2,"seconds":25,"equipment":"풀업 바","cue":"어깨너비로 바를 잡고 천천히 매달려요."}'`를 현재 `--program`, `--state`, `--db`로 실행하고 성공 후 반영 결과를 보고한다. 별도 승인 질문, 선택지, 직접 파일을 고치라는 답, 프레임워크 요청으로 넘기지 않는다.

준비 큐(모든 준비 카드 공통, 중립 해요체, 페르소나 말투 없음): 카드 모양은 인용 제목, 🎯 한 회 정의, 번호 단계, ⚠️ 한 줄로 고정이다. 큐가 없는 새 동작을 추가하면 첫 카드 전에 `program-plan prep-cue --json '{"action":"set","name":"<동작>","ko":{"rep_unit":"1회 = ...","steps":["...해요.","...해요."],"fault":"...해요."},"en":{...}}'` 로 큐 하나를 쓴 뒤 `prep-add`(cue 생략)를 실행한다. 단계는 1~4줄, 문장은 모두 해요체(`요`로 끝남), 번호·가운뎃점·이모지는 넣지 않는다. 오너가 “<동작> 큐 바꿔줘 ...”라고 하면 같은 `prep-cue set`으로 교체한다. 거절되면 reason(`cue_register`/`cue_shape`/`cue_glyph`)에 맞춰 고쳐 다시 호출한다. `prep.yaml`과 `files/program/prep_cue_overlay.json`은 직접 고치지 않는다(팩 업데이트에도 유지됨).
- 카탈로그 미등록 동작도 모델이 이름, 1~5세트, 양수 `reps` 또는 `seconds` 하나, 기구 문자열(`equipment`, 맨몸은 빈 문자열), 짧은 한국어 `cue`를 호출에 제공하면 수용한다. 오너가 말한 수치가 우선이며 나머지는 모델이 채운다. 근거 문헌이나 고정 카탈로그 일치를 추가 조건으로 만들지 않는다. 로컬 `prep.yaml` 카탈로그에 캐시하므로 다음 호출은 `session`, `name`, `sets`로 재사용할 수 있다. 매달리기는 첫 기본 항목(풀업 바, 25초)이다.
- 자동 구성의 4개/5분 예산은 오너 명시 추가에 적용하지 않는다. 명령은 해당 날 끝에 `owner_added`로 저장하며 다음 준비운동 카드의 목록·시간과 실행 순서에 반영한다. `prep-refresh`, 확정 재상담, `prep-preview`/`prep-apply`도 이 동작과 용량을 보존한다. 본운동 슬롯 수나 볼륨 감사 제한을 바꾸는 요청은 기존 수정 절차를 따른다.
- `files/program/prep.yaml` = THE prep SoT: which drill on which day / slot / phase,
  `display` text (verbatim contract), hold seconds. morning card (rx-calc -> rx-card.py)
  and live session (exercise-enter) both read only this file.
- `files/program/stretch-matrix.md` = prose "why" (setup, execution, common faults,
  evidence grade, time budget, placement rationale). no data status since 2026-08-21;
  code does not read it. disagrees with prep.yaml -> prep.yaml wins.
- retired sources: program.yaml `prep_drills`, `warmup.yaml`. any doc reading them as
  prep source = stale.
- structural / content change (add / drop / retarget drill, session-type prep block,
  K2 / injury model, U3 % basis) = workout-program change. value -> prep.yaml; why ->
  the stretch-matrix.md section.
- workout-session consumes both for delivery only (one drill at a time, buttons,
  timers, cues); does not own prep design.
- both files live in `files/program/` (user data: stretch-matrix carries measured
  injury info). code agrees: `rx-calc.cue_source_path` looks beside prep.yaml. ownership
  statement, not a move instruction.

## files/program/gym-layout.md -- zones + route (user-filled)

Holds zones A-G (owner-dictated), zone adjacency, zone hop matrix, drill / working slot
-> zone map. owner: workout-program. absent -> route axis OFF: every lift reported
UNMAPPED, left out of route cost, order proposals run on fatigue axis only. normal,
no guessing. ordering rules that use it: reference/placement.md.

## files/program/program-history.json -- rationale sidecar (DGN-773)

on-demand sidecar ("why is my program this shape"); split out of program.yaml so
set-arm / set-table do not parse prose per set. rx-calc / exercise-enter hydrate on
demand. holds:
- `safety_notes` -- per-slot safety / design prose, key `<day>.<slot>.<name>`: why this
  lift, why this weight / depth cap, why a primer, dated corrections.
- `changelog` -- program change history, each `date | what | how | why`.

READ FIRST (mandatory) on: "왜 이 종목이 여기 있어", "왜 이 무게야", "이거 언제 바뀌었어",
"왜 바꿨어", and right before dropping / swapping / moving a slot. never rebuild the
reason from memory or prior chat.

EDIT RULE: safety_note prose + changelog lines go ONLY here (moved 2026-08-19); never
back inline into program.yaml. structure change -> same turn update the matching
`safety_notes` key + a `changelog` entry.

매트 `prep-add`에는 에이전트가 해당 세션에 대해 판단한 `difficulty`와 한 줄 `difficulty_basis`가 필수다. 판단 기준·전체 세션별 입력은 [compose.md](compose.md#mat-difficulty-agent-judgment-at-composition)를 따른다. 기존 값이 없으면 자동 순위로 채우지 않고 명시적 재구성이 필요하다.
