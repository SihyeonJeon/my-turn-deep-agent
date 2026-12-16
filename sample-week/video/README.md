# 영상 재생

저장소 루트에서 설치를 마치고 각 명령 블록을 실행합니다. 입력과 녹화본은 예제 폴더에 있습니다.

| 영상 시각 | 보이는 일 | 명령 |
| --- | --- | --- |
| 00:00.00 ~ 00:34.44 | 첫 보고 뒤 남은 일, 창업자가 맡긴 일과 보고 수 | [01-sign.json](../events/01-sign.json) |
| 00:34.44 ~ 01:04.72 | 입구 문안 선택 요청, 재전송, 파일 조회, 알림 | S2 |
| 01:04.72 ~ 01:24.32 | 작업자가 거둔 요청과 운영자가 답한 요청 | S3 |
| 01:24.32 ~ 01:38.40 | 공개 승인과 로컬 발송함 | S4 승인 |
| 01:38.40 ~ 01:55.40 | A안과 B안, 승인 없이 답변 입력 | S4 선택 |
| 01:55.40 ~ 02:03.92 | 회신 폐기와 열린 항목 목록 | S4 거절 |
| 02:03.92 ~ 02:08.24 | 시간 제한 근거 | S5 기본 |
| 02:08.24 ~ 02:13.00 | 09:00 알림 | S5 기본 |
| 02:13.00 ~ 02:16.04 | 08:00 알림 | S5 즉시 |
| 02:16.04 ~ 02:19.08 | 19:00 모아 보는 알림 | S5 모음 |
| 02:19.08 ~ 02:23.44 | 설정별 알림 시각 | S5 기본 · S5 즉시 · S5 모음 |
| 02:23.44 ~ 02:49.04 | 기록 재생의 등재 수, 모델 비용과 남은 일 줄 수 | S6 |

첫 화면은 새 상태에서 `./ledger --state "$state" recorded sample-week/events/01-sign.json --tapes sample-week/proposals --compact`를 실행한 결과입니다. `state=$(mktemp -d)`로 상태 폴더를 만듭니다.

## S2

도구 호출은 `jq`로 읽습니다.

```sh
state=$(mktemp -d)
events=$(mktemp -d)
for event in 01-sign 02-repeat 03-restatement 04-window; do
  cp "sample-week/events/$event.json" "$events/"
done
tapes=sample-week/proposals
trace="$state/jobs/starhall/traces/03-restatement-starhall.jsonl"
tool_calls='select(.kind == "tool_call") | .data |
  if .name == "read_file" then [.name, .args.file_path] | join(" ")
  elif .name == "submit_changes" then [.name, .args.rationale] | join(" ")
  else empty end'
./ledger --state "$state" recorded "$events" --tapes "$tapes" --compact
jq -r "$tool_calls" "$trace"
```

## S3

```sh
state=$(mktemp -d)
seed=$(mktemp -d)
events=$(mktemp -d)
for event in 08-default 09-window; do
  cp "sample-week/events/$event.json" "$seed/"
done
for event in 05-permission 06-withdrawal 07-window 10-quick-ask 11-quick-answer 12-quick-window; do
  cp "sample-week/events/$event.json" "$events/"
done
./ledger --state "$state" recorded "$seed" --tapes sample-week/proposals --json >/dev/null
./ledger --state "$state" recorded "$events" --tapes sample-week/proposals --compact
```

## S4 승인

```sh
state=$(mktemp -d)
./ledger --state "$state" recorded sample-week/events --tapes sample-week/proposals --json >/dev/null
./ledger --state "$state" review-item paperforest approve-public-release --draft-tape sample-week/reply-draft.json --json > "$state/review.json"
run=$(.venv/bin/python -c 'import json,sys; print(json.load(open(sys.argv[1]))["run"])' "$state/review.json")
.venv/bin/python -c 'import json,sys; row=json.load(open(sys.argv[1])); print(sys.argv[2], "·", row["run"]); print(); print(row["draft"])' "$state/review.json" "승인 대기"
./ledger --state "$state" review "$run" approve
./ledger --state "$state" outbox
```

## S4 선택

```sh
state=$(mktemp -d)
./ledger --state "$state" recorded sample-week/events/01-sign.json --tapes sample-week/proposals --json >/dev/null
./ledger --state "$state" review-item starhall entrance-sign-final-copy --draft-tape sample-week/choice-draft.json --json > "$state/review.json"
run=$(.venv/bin/python -c 'import json,sys; print(json.load(open(sys.argv[1]))["run"])' "$state/review.json")
.venv/bin/python -c 'import json,sys; row=json.load(open(sys.argv[1])); print(sys.argv[2], "·", row["run"]); print(); print(row["draft"])' "$state/review.json" "운영자 답변 필요"
./ledger --state "$state" review "$run" approve || test "$?" -eq 2
cat sample-week/choice.txt
./ledger --state "$state" review "$run" edit --text-file sample-week/choice.txt
./ledger --state "$state" outbox
```

## S4 거절

```sh
state=$(mktemp -d)
./ledger --state "$state" recorded sample-week/events --tapes sample-week/proposals --json >/dev/null
./ledger --state "$state" review-item paperforest approve-public-release --draft-tape sample-week/reply-draft.json --json > "$state/review.json"
run=$(.venv/bin/python -c 'import json,sys; print(json.load(open(sys.argv[1]))["run"])' "$state/review.json")
.venv/bin/python -c 'import json,sys; row=json.load(open(sys.argv[1])); print(sys.argv[2], "·", row["run"]); print(); print(row["draft"])' "$state/review.json" "승인 대기"
./ledger --state "$state" review "$run" reject
./ledger --state "$state" outbox
./ledger --state "$state" list
```

## S5 기본

```sh
state=$(mktemp -d)
seed=$(mktemp -d)
events=$(mktemp -d)
for event in 01-sign 02-repeat 03-restatement 04-window 05-permission 06-withdrawal 07-window 08-default 09-window 10-quick-ask 11-quick-answer 12-quick-window 13-choice 14-deadline 15-receipt 16-unassigned 20-monday-evening; do
  cp "sample-week/events/$event.json" "$seed/"
done
for event in 17-review 18-window 19-quiet-end 21-sunday-evening; do
  cp "sample-week/events/$event.json" "$events/"
done
./ledger --state "$state" --preferences preferences.json recorded "$seed" --tapes sample-week/proposals --json >/dev/null
./ledger --state "$state" --preferences preferences.json recorded "$events" --tapes sample-week/proposals --compact
```

## S5 즉시

```sh
state=$(mktemp -d)
seed=$(mktemp -d)
events=$(mktemp -d)
for event in 01-sign 02-repeat 03-restatement 04-window 05-permission 06-withdrawal 07-window 08-default 09-window 10-quick-ask 11-quick-answer 12-quick-window 13-choice 14-deadline 15-receipt 16-unassigned 20-monday-evening; do
  cp "sample-week/events/$event.json" "$seed/"
done
for event in 17-review 18-window 19-quiet-end 21-sunday-evening; do
  cp "sample-week/events/$event.json" "$events/"
done
./ledger --state "$state" --preferences sample-week/preferences-immediate.json recorded "$seed" --tapes sample-week/proposals --json >/dev/null
./ledger --state "$state" --preferences sample-week/preferences-immediate.json recorded "$events" --tapes sample-week/proposals --compact
```

## S5 모음

```sh
state=$(mktemp -d)
seed=$(mktemp -d)
events=$(mktemp -d)
for event in 01-sign 02-repeat 03-restatement 04-window 05-permission 06-withdrawal 07-window 08-default 09-window 10-quick-ask 11-quick-answer 12-quick-window 13-choice 14-deadline 15-receipt 16-unassigned 20-monday-evening; do
  cp "sample-week/events/$event.json" "$seed/"
done
for event in 17-review 18-window 19-quiet-end 21-sunday-evening; do
  cp "sample-week/events/$event.json" "$events/"
done
./ledger --state "$state" --preferences sample-week/preferences-batched.json recorded "$seed" --tapes sample-week/proposals --json >/dev/null
./ledger --state "$state" --preferences sample-week/preferences-batched.json recorded "$events" --tapes sample-week/proposals --compact
```

## S6
영상의 측정 수치는 본문 표에서 읽을 수 있습니다. 아래 명령은 예제의 남은 일을 출력합니다.

```sh
state=$(mktemp -d)
./ledger --state "$state" recorded sample-week/events --tapes sample-week/proposals --compact
```
