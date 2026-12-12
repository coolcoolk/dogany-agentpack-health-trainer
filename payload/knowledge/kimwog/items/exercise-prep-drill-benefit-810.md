---
# Per-drill prep / cooldown benefit scores by caution site and lift pattern,
# graded and sourced, as warehouse data instead of a table inside trainer
# code. Item number 810 is this branch's claim from block 810..814; renumber
# at the consolidation merge.
id: exercise/prep-drill-benefit-810
domain: exercise
grade: D (scoring rule and the drill-to-family mapping are curation; each score carries the grade of the claim it rests on -- B for the knee family ordering of 078, C for the shoulder ER + scapular families of 074 / 065 and the plantar heel raise over stretching of 088, D for every coverage-only score)
lane: "@gym-craft"
locale: universal
as_of: 2026-11-11
contested: no
sources:
  - "exercise/knee-prep-hip-adductor-abductor-078"  # knee: posterolateral hip family priority 1, adductor priority 3
  - "exercise/shoulder-prehab-dose-074"  # shoulder: ER + scapular, never scapular-only
  - "exercise/shoulder-prep-specific-vs-general-065"  # primer row; band / cable / machine ER and halo not separated
  - "exercise/shoulder-pressing-selection-cuff-work-064"  # resisted, progressed cuff work carries the effect
  - "exercise/serratus-anterior-integration-019"  # wall slide as serratus upward-rotation drill
  - "exercise/plantar-heel-pain-lifter-foot-rules-088"  # heel raise beat stretching at 3 months; placement after main lifts
  - "exercise/elbow-tendinopathy-pulling-lifter-rules-089"  # elbow lever is forearm loading, not a prep drill
  - "exercise/low-back-pain-lifter-loading-059"  # loading and swaps, not prep drills
  - "exercise/activation-priming-by-pattern-evidence-730"  # ramp carries the warm-up; primers add nothing shown
  - "exercise/activation-rules-by-pattern-731"  # unranked pattern menus
  - "exercise/caution-severity-ladder-056"  # rung weights the composition rule reads
  - "exercise/exercise-library-765"  # library records for the drills; sources registry
  - "framework:GRADE -- a score of 2 needs a warehouse item that separates drill families for that site; coverage (score 1) is the trainer catalog's membership, graded D, and carries no comparative claim. No score rests on EMG (013), tool ownership or catalog order."
applicability:
  axes:
    - key: injury_history
      type: categorical
      role: soft
      unknown_policy: hedge
prep_benefits:
  schema_version: 1
  directory: library
  file: prep-benefits.json
  drill_records: 31
  score_records: 85
  gaps_only_codes: 13
claim: >
  Which prep or cooldown drill to pick for a caution site or a lift pattern
  is a per-drill, per-site ordinal score kept in the warehouse with its
  grade, basis and sources. Most drills tie: only three separations are
  sourced -- posterolateral hip work (bridge, band abduction, clamshell)
  over adductor and mobility work for the knee, external rotation plus a
  scapular drill over other shoulder drills, and the heavy-slow heel raise
  over stretching or mobility for the plantar site. Pattern primers all tie
  because the lift's own ramp carries the warm-up.
reasoning: >
  A tie is the honest default: almost no trial compares warm-up drills with
  each other. Where a graded item ranks drill families for a site, the
  score follows it; elsewhere the score only records coverage so a planner
  can tell a drill that serves the site from one that does not. The user's
  own recorded sites decide which site scores count and how much; a user's
  own drill note can lead or remove a drill for that user but never changes
  the verified score.
---

# exercise/prep-drill-benefit-810 -- 준비운동 드릴 점수표 (부위별·동작별)

**한 줄 그림:** 드릴끼리 비교한 연구는 거의 없어서 대부분 동점(1)이다. 근거가 갈라 주는 곳은 세 군데뿐이다:
무릎은 엉덩이 바깥·뒤쪽 운동(브리지·밴드 벌림·클램쉘), 어깨는 외회전+견갑 드릴, 족저는 천천히 하는 한발 뒤꿈치 들기.

The machine payload is `library/prep-benefits.json` beside the exercise
library. Each drill code has `sites` and `patterns` maps; each entry is
`{score, grade, basis, sources, tie}`. `sources` cite warehouse item IDs
first, then library source keys (the trainer catalog snapshot is the source
key `prep_catalog`, coverage only). `tie` says, per record, whether sources
separate it from the other drills at that site. `areas` (abs, glutes,
adductors) are unscored muscle areas carried over from the catalog.
`catalog.drill_codes` is the trainer catalog snapshot; every code has a
record or sits in `gaps_only` with a line in the module GAPS.

## Scale

| Score | Meaning |
|---:|---|
| absent (0) | no coverage claim |
| 1 | serves this site / pattern; no source ranks it above the other 1s |
| 2 | a graded item names this drill family as the site's supported lever |

Scores compare drills within one site or one pattern only. They are never
summed into an effect size, and never raised by owning a tool.

## Separations that are sourced

| Site | Score 2 | Score 1 | Grade | Basis |
|---|---|---|---|---|
| knee | glute_bridge, loop_band_lateral_walk, loop_band_clamshell | hip_knee_mobility, ankle_mobility, adductor_squeeze, hip_adduction_machine | B | 078 priority table; adduction added nothing (RCT); prep placement D |
| shoulder | cable_external_rotation, band_external_rotation, wall_slide, band_pull_apart | thoracic_rotation, shoulder_circles, dumbbell_halo, pallof_press, cable_pallof_press | C | 074 / 065 ER + scapular families; no head-to-head (halo vs ER) |
| plantar, foot | single_leg_calf_raise | ankle_mobility, stretch_calves (plantar) | C | 088: heel raise beat stretching at 3 months, one small RCT |

Every other site (hip, lower back, upper back, elbow, wrist, ankle, calf,
hamstring) and every pattern is all 1s: see GAPS.

## Composition with the user's custom layer

The verified scores are the same for everyone. What is personal lives in
the instance, never here:

1. **Recorded caution sites.** Only sites the user has recorded (kit safety
   ledger, read through the 056 ladder) are scored, and only in sessions
   that load them. Site weight = 1 + the 056 rung weight (mild 1,
   history-old 2, history-recent / undated / current-load-pain 3). Closed
   rungs (current-other, red-flag) get no prep: they go to pain-triage.
2. **Slot order.** The heaviest-weighted site's slot is filled first. Within
   a slot: a drill the user named for that site leads; then the site score;
   then how much the drill also serves the user's OTHER recorded sites
   (their weight x score); then the session's pattern score; then catalog
   order. Equipment usability is filtered before ranking.
3. **User drill notes.** The user's local exercise-library layer (the
   custom file of the library's curation contract, key
   `prep_benefits.notes`) holds `{drill, site|null, stance, text}` with
   stance `prefer` (leads that site's slot), `avoid` (removed for that site,
   or everywhere when site is null -- e.g. "that drill hurts my wrist") or
   `note` (shown, not ranked). A note never edits a verified score.
4. **User drills.** A drill the user does that the warehouse lacks is a
   `user_custom` record under `prep_benefits.drills`, score at most 1. A
   user's experience is not a sourced separation; promotion to a higher
   score goes through the weekly curation review with a source.

The library tool's `prep-rank` command is the reference implementation of
this order; its `prep-validate` command is the coverage gate.

## 한국어 요약 (답변용)

- 준비운동 드릴은 대부분 "어느 게 더 낫다"는 근거가 없다. 그래서 점수가 같으면 같다고 말한다.
- 무릎: 브리지·미니밴드 사이드 워크·클램쉘(엉덩이 바깥·뒤)이 내전근 운동·가동성 드릴보다 앞선다(078, B).
  사용자가 직접 말한 드릴(예: 어덕션)은 그 사람의 무릎 칸 맨 앞에 둔다. 점수는 바꾸지 않는다.
- 어깨: 밴드·케이블 외회전과 견갑 드릴(월 슬라이드·밴드 풀어파트)이 앞선다(074·065, C).
  밴드냐 케이블이냐는 근거가 없어 동점이다.
- 족저: 천천히 하는 한발 뒤꿈치 들기가 스트레칭보다 앞선다(088, C). 다만 088은 이걸 본운동 뒤에 둔다.
- 동작별 준비 드릴은 전부 동점이다. 준비의 핵심은 그 운동을 가볍게 올려 가는 램프 세트다(730·731).
- 다친 부위는 사용자 기록에서 읽고, 최근일수록 그 부위 칸이 먼저 채워진다. 지금 아프거나 위험 신호가
  있으면 드릴이 아니라 통증 확인으로 보낸다.
