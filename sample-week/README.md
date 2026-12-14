# 가상 예제 실행과 회신 검토

저장소 루트에서 실행합니다. [의존성 설치와 일주일 예제](../README.md)

```sh
sample_state=$(mktemp -d)
.venv/bin/python task_ledger.py --state "$sample_state" recorded sample-week/events \
  --tapes sample-week/proposals
.venv/bin/python task_ledger.py --state "$sample_state" review-item paperforest approve-public-release \
  --draft-tape sample-week/reply-draft.json
```

초안은 공개 요청을 인용하고 공개를 승인한다는 회신을 보여 줍니다. 화면의 실행 키를 `sample_review`에 넣고 명령 하나를 실행합니다. 다른 분기를 보려면 새 상태 폴더에서 주간 예제와 검토를 다시 엽니다.

```sh
.venv/bin/python task_ledger.py --state "$sample_state" review "$sample_review" approve
.venv/bin/python task_ledger.py --state "$sample_state" review "$sample_review" edit --text-file sample-week/edit.txt
.venv/bin/python task_ledger.py --state "$sample_state" review "$sample_review" reject
.venv/bin/python task_ledger.py --state "$sample_state" outbox
```

승인과 수정은 회신을 로컬 발송함에 넣고 항목을 답변 처리합니다. 거절은 회신을 폐기하고 항목을 닫습니다. 검토는 SQLite에 저장한 지점부터 재개됩니다. `review-item`, `review`와 `outbox`의 JSON 출력은 `--json`으로 봅니다.

## 표지 문안 선택

월요일 요청만 읽으면 표지 문안 선택이 열려 있습니다. 검토 화면에는 A안과 B안의 원문이 표시됩니다.

```sh
choice_state=$(mktemp -d)
.venv/bin/python task_ledger.py --state "$choice_state" recorded sample-week/events/01-sign.json \
  --tapes sample-week/proposals
.venv/bin/python task_ledger.py --state "$choice_state" review-item starhall entrance-sign-final-copy \
  --draft-tape sample-week/choice-draft.json
```

화면의 실행 키를 `choice_review`에 넣습니다. `approve`를 실행하면 답변 입력을 요청합니다. `edit`로 A안을 답변하면 회신과 인용을 로컬 발송함에 기록합니다.

```sh
.venv/bin/python task_ledger.py --state "$choice_state" review "$choice_review" edit --text-file sample-week/choice.txt
.venv/bin/python task_ledger.py --state "$choice_state" outbox
```

녹화 재생에는 API 키가 필요 없습니다. 본인 키로 새 초안을 만들 때는 `--draft-tape`를 빼고 실행합니다. Haiku가 검증 가능한 초안을 내지 못하면 Sonnet으로 다시 시도합니다. [실행 기록](records/)에는 21개 입력, 승인·수정·거절과 A/B 선택 추적이 있습니다.

## 운영자가 할 일

금요일 지도 제출 요청까지 재생합니다. 인쇄소 접수 보고에서 발주자 계정과 마감 시각을 인용합니다. 제출을 마치면 `done`으로 완료를 기록할 수 있습니다.

```sh
print_state=$(mktemp -d)
print_events=$(mktemp -d)
for event in 05-permission 06-withdrawal 07-window 14-deadline; do
  cp "sample-week/events/$event.json" "$print_events/"
done
.venv/bin/python task_ledger.py --state "$print_state" recorded "$print_events" \
  --tapes sample-week/proposals
.venv/bin/python task_ledger.py --state "$print_state" review-item windmap windmap-final-submit \
  --draft-tape sample-week/owner-action-draft.json
```

실행 키를 `print_review`에 넣습니다. 메모를 남기려면 `--text-file`로 메모 파일을 지정합니다.

```sh
.venv/bin/python task_ledger.py --state "$print_state" review "$print_review" done
.venv/bin/python task_ledger.py --state "$print_state" outbox
```
