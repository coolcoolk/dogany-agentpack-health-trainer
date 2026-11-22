# lattice-jit.md

이 문서는 calc_rx가 needs_lattice 플래그를 반환했을 때 읽는다 (loading 마킹된 이산하중 기구인데 격자 미등록/불완전한 슬롯).

---

## JIT 기구 격자 등록 (F17, owner 2026-10-20)

`needs_lattice`가 있으면 `exercise-enter`의 기구 확인 흐름과
`reference/weight-realization.md`의 stack learning을 따른다.
과거 기록·체중·같은 패턴을 근거로 도구가 제시한 구체적 시작 무게를
provisional로 안내하면서, 스택 눈금이나 사진으로 실제 기구를 확인한다.
확인된 격자가 있으면 모든 처방을 그 격자에 스냅한다.

## 질의 문구

`JIT_CALIBRATION need=yes ask=`가 있으면 그 문구를 그대로 전달한다.
`MACHINE_PHOTO ... cmd=`가 있으면 사진의 눈금을 읽고 그 명령으로 등록한다.
해당 기구 하나를 필요한 순간에 확인한다. 절차는
`reference/exercise-entry.md`의 stack photo reading을 따른다.

## 저장 명령

오너 답을 받으면 출력된 등록 명령으로 실제 눈금을 저장한 뒤 같은 처방을 다시 실현한다.
기존 inline 격자 경로의 명령은 다음과 같다:
```
service/health/lattice-set <slot> --type <even|stack|standard> --base <b> --step <s>
```
저장 후 calc_rx가 자동 스냅하고, 저장된 값을 다음 호출부터 재사용한다.

## 미등록 상태로 진행 시

스택 사진 요청과 함께 구체적 시작 무게를 provisional로 제시한다.
무게와 근거는 도구 출력에서 가져오고, `provisional == 1`의 표시는
`reference/weight-realization.md`를 따른다. 실제 수행 무게로 기록하고 피드백으로 다듬는다.

## 근거 및 스코프

F17은 확인된 격자에서 실현 가능한 처방을 보장한다. 미등록 기구는 잠정 시작 무게로
진행하며 실제 눈금을 배우고, 등록 후에는 그 격자에 맞춘다
(owner 2026-10-20, MEMORY.md:4982, 4984).
interim/씸: 이건 program.yaml inline 격자 위 interim JIT다. gym-스코프 기구 레지스트리 + 사영 엔진 프리미티브는 후속 프레임워크 랜딩(AX 3층 / DGN-387 확장). cross-ref: design notes `2026-08-07-ax-exercise-attribute-model.md`.

lattice 술어(rx-calc:414) = code enforces; code is SoT: service/health/rx-calc.
