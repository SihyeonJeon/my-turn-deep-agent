# 작업자 보고에서 내 할 일 찾기

여러 대회를 동시에 준비하는 1인 창업자를 위한 개인 에이전트입니다. 작업자 보고, 저장된 대회 공지, 앞선 알림과 답변, 위임 내용를 읽고 창업자가 처리할 일을 고릅니다. 대회 접수와 팀명 잠금처럼 시각이 다른 항목은 각 공지를 대조합니다. 반복 요청은 기록으로 남기고, 새로 할 일이 생기면 짧은 카드와 원문 인용을 보여 줍니다.

## 설치

Python 3.11 이상이 필요합니다.

```sh
uv venv
uv pip sync requirements.txt
```

## 실행

```sh
# 녹화된 모델 응답으로 한 건 재생
.venv/bin/python run.py recorded events/05-team-lock.json

# 파일을 차례로 읽고 녹화된 응답으로 재생
.venv/bin/python run.py events events/

# 새 모델 응답으로 한 건 실행. ANTHROPIC_API_KEY는 환경 변수로 지정
.venv/bin/python run.py live events/05-team-lock.json --model anthropic:claude-sonnet-5-5

# 이벤트 폴더에서 새 모델 응답을 받기. OPENAI_API_KEY는 환경 변수로 지정
.venv/bin/python run.py events events/ --model openai:gpt-6-luna
```

입력은 `events/`의 JSON 예제를 참고하세요. `at`에는 시간대를 포함하고, `history`에는 이벤트 시점까지 전달한 알림과 운영자 답변을 담습니다. 예제의 대회와 계정은 가명이며 날짜는 재생용입니다. 모델에는 저장된 문서가 전달됩니다. LangSmith 키가 설정된 라이브 실행에서는 추적이 활성화됩니다. 로컬 기록만 쓰려면 `--no-trace`를 사용하세요. 기본 기록 위치는 `runs/`이며 `--state <폴더>`는 하위 명령 앞에 지정합니다.

## 위임, 답변 이력, 알림 선호

```sh
.venv/bin/python run.py recorded events/06-delegated-consent.json
.venv/bin/python run.py recorded variants/consent-approval.json

.venv/bin/python run.py recorded events/07-account-already-answered.json
.venv/bin/python run.py recorded variants/account-without-history.json

.venv/bin/python run.py recorded variants/contact-digest.json
.venv/bin/python run.py recorded variants/contact-immediate.json
```

## 회신 승인

```sh
.venv/bin/python run.py list pending
.venv/bin/python run.py review RUN_ID reject
.venv/bin/python run.py list outbox
.venv/bin/python run.py list reviews
```

`approve`를 쓰면 검토한 문안이 로컬 발송함에 저장됩니다. 거절하면 검토 이력만 저장됩니다. 발송함은 예제용 SQLite 테이블입니다. Slack, 메일, 사이트 연동은 구현 대상에서 제외했습니다. 이벤트마다 발송함에는 회신 한 건을 저장합니다. `list digest --through 2027-02-20T19:00:00+09:00`으로 해당 시각까지 예정된 카드를 볼 수 있습니다.

## 구현

Deep Agents가 도구로 사건 기록을 읽고 결과와 인용을 제출합니다. 앱은 인용을 원문과 대조하고, 결과와 도구 호출을 JSONL로 기록합니다. 검토와 발송함은 SQLite 트랜잭션으로 처리합니다. 녹화 재생은 입력 해시를 대조한 후 모델 응답을 재사용하고 읽기 도구와 검증을 다시 실행합니다. 공개 녹화의 토큰과 비용은 당시 모델 사용량입니다.

## 파일을 찾는 모드

새 실행기는 Deep Agents의 파일 도구를 씁니다. 보고와 위임 문서를 읽고, 필요할 때 공지 저장본과 앞선 답변을 엽니다. 실행 기록에는 읽은 경로, 원문 인용, 결과가 들어갑니다.

```sh
.venv/bin/python workspace.py recorded events-workspace/05-team-lock.json
.venv/bin/python workspace.py events events-workspace/
.venv/bin/python workspace.py live events-workspace/05-team-lock.json --model anthropic:claude-sonnet-5-5
.venv/bin/python workspace.py live events-workspace/05-team-lock.json --cascade
```

`--cascade`는 Haiku로 시작하고, Haiku가 불확실하다고 보고하거나 결과 검증을 통과하지 못하면 Sonnet으로 넘깁니다. 로컬 기록만 사용하려면 `--no-trace`를 지정합니다.

### 회신 검토와 기록

```sh
.venv/bin/python workspace.py list review_state
.venv/bin/python workspace.py review RUN_ID approve
.venv/bin/python workspace.py review RUN_ID edit --text-file edit.txt
.venv/bin/python workspace.py review RUN_ID reject --text-file reason.txt --suppress
.venv/bin/python workspace.py review RUN_ID cancel --text-file reason.txt
.venv/bin/python workspace.py list replies
.venv/bin/python workspace.py feedback TOPIC answer answer.txt --at 2027-02-12T18:10:00+09:00
.venv/bin/python workspace.py feedback TOPIC resolved done.txt --at 2027-02-13T12:00:00+09:00
.venv/bin/python workspace.py tick 2027-02-14T09:00:00+09:00
```

승인·수정·거절은 저장된 체크포인트에서 재개됩니다. 취소는 도구 실행을 거절하고 취소 기록을 남깁니다. 회신은 보조 에이전트임을 밝힙니다. 운영자 답변을 전달할 때는 답변의 날짜와 원문을 인용합니다. 이벤트의 `relay`가 `automatic`이면 이 인용이 검증된 경우에만 클릭 없이 로컬 발송함에 담습니다. `review` 설정에서는 검토를 요청합니다. 점검 시각이 기한의 24시간 이내에 들어오면 미해결 건을 한 번 더 보여 줍니다.

### 읽기 전용 도그푸딩

```sh
.venv/bin/python live_dogfood.py private-thread-settings.json private-live-output/
```

설정에는 T3 스레드 ID와 로컬 주제 키가 필요합니다. 첫 실행은 수집 위치를 잡고, 이후 실행이 새 보고를 읽습니다. 첫 실행에서 보이는 보고까지 처리하려면 `--include-current`를 지정하세요. 결과는 일일 JSONL에 저장됩니다. 운영자 입력은 원문 후보로 보관합니다. 이력에 반영할 답변은 `workspace.py feedback`으로 등록합니다.

### 답변이 이어지는 예제

```sh
PYTHON=.venv/bin/python
STATE=runs/rejection-example
RUN=$("$PYTHON" workspace.py --state "$STATE" recorded scenarios-workspace/reject-before.json | jq -r .run)
"$PYTHON" workspace.py --state "$STATE" review "$RUN" reject \
  --text-file scenarios-workspace/feedback/reject.txt --suppress --at 2027-02-12T18:10:00+09:00
"$PYTHON" workspace.py --state "$STATE" recorded scenarios-workspace/reject-after.json
"$PYTHON" workspace.py --state "$STATE" list replies
```

승인, 수정, 취소 예제는 전용 상태 폴더에서 실행하고 파일명과 검토 명령을 각각 바꿉니다. 취소 예제에도 `--suppress`를 지정합니다. 이전 계정 답변 예제는 `answer-before.json`을 재생한 후 `feedback account answer scenarios-workspace/feedback/answer.txt --at 2027-02-12T18:10:00+09:00`을 실행하고 `answer-after.json`을 재생합니다.

## 대회마다 남은 일

`task_ledger.py`는 대회마다 작업 파일을 둡니다. 작업자 보고, 운영자 답변, 공지 저장본과 시간 이벤트를 읽으며 새 요청, 준비 완료, 기한 변경, 완료와 취소를 기록합니다. 새 요청과 상태 변화에만 알림을 기록합니다.

```sh
.venv/bin/python task_ledger.py events ledger-examples/
.venv/bin/python task_ledger.py --state runs/another-ledger events ledger-examples/
.venv/bin/python task_ledger.py live ledger-examples/01-coming-up.json --model anthropic:claude-sonnet-5-5
.venv/bin/python task_ledger.py list
```

알림은 기본 30분이 지나도 답을 기다리는 일에만 기록합니다. 그 사이 운영자가 해당 스레드에 글을 쓰거나 일이 끝나면 넘어갑니다. 30분 이내가 기한이면 바로 알립니다. 일마다 기한이 유지되는 동안 임박 알림은 한 번만 나옵니다. `--timing 0`은 즉시 알리고, `--timing 19:00`은 하루 한 번 알립니다. 시각은 한국 시간입니다. 이전 녹화는 당시의 입력과 알림으로 재생합니다.

```sh
.venv/bin/python task_ledger.py --state runs/review-ledger recorded ledger-examples/01-coming-up.json
.venv/bin/python task_ledger.py --state runs/review-ledger recorded ledger-examples/02-same-report.json
.venv/bin/python task_ledger.py --state runs/review-ledger recorded ledger-examples/03-digest-tick.json
.venv/bin/python task_ledger.py --state runs/review-ledger recorded ledger-examples/04-page-and-ready.json
.venv/bin/python task_ledger.py --state runs/review-ledger review-item festival-team choose-public-team-name
.venv/bin/python task_ledger.py --state runs/review-ledger review RUN_ID reject
```

회신 검토는 로컬 체크포인트에서 재개됩니다. 승인과 수정은 발송함에만 반영됩니다. 참가 신청이나 본인 인증의 완료는 운영자 응답이나 별도 완료 이벤트에 따릅니다.

```sh
.venv/bin/python live_ledger.py private-thread-settings.json private-live-output/
```

T3 읽기 전용 모드는 알려진 스레드를 한 번 읽고 종료합니다. 새 대회는 저장된 현황이나 최근 메시지로 첫 목록을 채웁니다. 이때 과거 알림은 생략합니다. 연결된 대회는 `--seed-open`으로 현황 저장본을 추가할 수 있습니다. 출처 목록을 설정하면 인용된 페이지의 로컬 저장본을 첨부할 수 있습니다. 결과는 로컬의 `standing-list.md`, 일일 기록과 작업 파일에서 볼 수 있습니다.

T3 CLI의 역할 표시는 작성자를 보증할 수 없습니다. 운영자의 답변을 검증했으면 `kind: operator`인 이벤트 JSON 배열을 `live_ledger.py --owner-events`에 전달하세요. 원래 답변 시각과 목록에 적용한 시각을 기록합니다.

작성자를 검증한 글의 시각은 `--owner-activity`로 넘길 수 있습니다. 해당 스레드에 그 시각에 남긴 글이 있으면 대기 중인 알림을 건너뜁니다.

[가상 1주일 예제](sample-week/README.md)는 세 작업의 보고, 알림, 운영자 응답과 승인·수정·거절을 재생합니다.
