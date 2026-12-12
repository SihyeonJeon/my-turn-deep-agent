# An invented week

From February 15 to 21, 2027, three fictional jobs prepare an astronomy exhibit, a printed map, and a sound archive. The reports, jobs, and decisions were written for this sample.

With the dependencies from the repository installed, run these commands from the repository root. Each invocation of the week uses a fresh local state directory.

```sh
sample_state=$(mktemp -d)
python task_ledger.py --state "$sample_state" recorded sample-week/events \
  --tapes sample-week/proposals
```

Recorded mode replays the original model and file-tool decisions. It requires no keys or network. The sequence produces three local notices.

| Event | Result |
| --- | --- |
| 01 to 03 | The exhibit's print approval enters the list. The identical reminder is silent. The assistant issues one notice after 30 minutes, with its source excerpt. |
| 04 to 06 | The map worker retracts the photo request before 30 minutes. The item is dropped and stays silent. |
| 07 to 08 | The sound worker states a default and proceeds without an owner decision. |
| 09 | The owner selects A for the exhibit. The open item closes. |
| 10 to 11 | The map filing is due in 20 minutes, so the notice goes out immediately to the local record. The receipt closes the item. |
| 12 to 13 | The sound archive is ready for approval and remains open for the review below. |

Open the durable approval from the recorded state.

```sh
python task_ledger.py --state "$sample_state" review-item paperforest approve-final-file-release
```

Copy the printed `run` value into `sample_review`. Run one of these commands in a separate process. To try another route, replay into a fresh directory and open a new review. The three checked-in review records show the same checkpoint resumed each way.

```sh
python task_ledger.py --state "$sample_state" review "$sample_review" approve
python task_ledger.py --state "$sample_state" review "$sample_review" edit --text-file sample-week/edit.txt
python task_ledger.py --state "$sample_state" review "$sample_review" reject
```

Approval and edit write the assistant's reviewed draft to a local outbox. Rejection drops the item and writes a review receipt. The week includes no external delivery.

To run fresh inference, supply your own `ANTHROPIC_API_KEY` through the environment and use a new state directory. The recorded review key above belongs to the recorded run. Use the open item key printed by your live run for its review.

```sh
sample_live=$(mktemp -d)
python task_ledger.py --state "$sample_live" live sample-week/events
python task_ledger.py --state "$sample_live" list
```

The `records/` directory contains 13 event receipts and three durable review traces. The model recordings under `proposals/` retain the file-tool calls used for offline playback.
