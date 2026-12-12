# 가상 예제 실행과 회신 검토

저장소 루트에서 실행합니다. [의존성 설치와 일주일 예제](../README.md)

```sh
sample_state=$(mktemp -d)
.venv/bin/python task_ledger.py --state "$sample_state" recorded sample-week/events \
  --tapes sample-week/proposals
```

마지막에 남은 종이숲 공개 승인 항목을 열어 검토를 시작합니다.

```sh
.venv/bin/python task_ledger.py --state "$sample_state" review-item paperforest approve-public-release
```

출력의 `run` 값을 `sample_review`에 넣고 아래 세 명령 중 하나를 실행합니다. 다른 응답도 재생하려면 새 상태 폴더에서 주간 예제를 실행하고 검토를 다시 엽니다.

```sh
.venv/bin/python task_ledger.py --state "$sample_state" review "$sample_review" approve
.venv/bin/python task_ledger.py --state "$sample_state" review "$sample_review" edit --text-file sample-week/edit.txt
.venv/bin/python task_ledger.py --state "$sample_state" review "$sample_review" reject
```

승인과 수정은 로컬 발송함에 한 건을 남기고, 거절은 항목을 닫습니다. 별도 프로세스의 검토 명령이 저장한 체크포인트를 재개합니다. 라이브 실행의 경우 남은 항목의 키는 `task_ledger.py --state "$sample_state" list`에서 살펴볼 수 있습니다.

[실행 기록](records/)에는 18개 입력의 결과과 승인·수정·거절 추적 3개가 있습니다. [녹화 응답](proposals/)은 재생에 필요한 모델 메시지와 파일 도구 호출을 담습니다.
