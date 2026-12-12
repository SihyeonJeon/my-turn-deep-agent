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
