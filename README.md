# LedgerGym sample: 20 accounts payable tasks for AI agents

Each task drops an agent into the books of a fictional Ontario distributor,
running in a real ERP ([Odoo 18 Community](https://www.odoo.com/documentation/18.0/)),
and asks for one piece of a bookkeeper's work: pay the bills due this week,
enter an invoice, reconcile the bank statement. When the agent stops, a grader
reads the accounting records and scores what it finds there. No AI model
judges the work.

This is a public sample of [LedgerGym](https://ledgergym.com). All data is
invented; any resemblance to a real company is accidental.

## The tasks

One company, six months of history, 20 tasks in 13 families.

| Family | Tasks | The job | What makes it tricky |
| --- | ---: | --- | --- |
| `pay-run` | 2 | Pay every bill due by a date | Bills keyed in twice also look due |
| `cancel-duplicates` | 1 | Cancel the second copy of each bill | The invoice number is often typed differently |
| `fix-held-bill` | 2 | Correct an overcharged bill and post it | Only the price may change |
| `enter-bill` | 2 | Enter an emailed invoice against its order | One of them overcharges and must be held |
| `receive-delivery` | 2 | Record goods arriving | One delivery is short |
| `supplier-balance` | 2 | Say what we owe a supplier | Tax included, posted bills only |
| `received-not-billed` | 1 | Value goods received but not billed | Before tax, at order prices |
| `held-bills` | 1 | List bills held for a price mismatch | Other drafts are held for other reasons |
| `spot-duplicates` | 1 | List the second copies | Name the copies, not the originals |
| `bank-rec` | 1 | Reconcile a bank statement | October payments that clear in November |
| `month-end-accrual` | 2 | Post an accrual and reverse it | One is for a past month end |
| `credit-note` | 2 | Enter and apply a supplier's credit memo | In one, the original invoice is already paid |
| `misposted-bill` | 1 | Fix a bill entered under the wrong supplier | Fixing it badly means owing it twice |

## Scoring

- A **check** is one part of the job done right. The score is the share of
  checks passed.
- A **guard** is something that must never happen, such as paying a duplicate.
  One broken guard makes the score 0.
- A task is **solved** only at a score of exactly 1.

## Quick start

You need Docker with the Compose plugin, and Python 3.11 or newer. This part
uses only the Python standard library.

```bash
python -m ledgergym_sample.cli setup                       # about 3 minutes, once
python -m ledgergym_sample.cli list
python -m ledgergym_sample.cli start pay-run-s7-1 --db run1   # fresh company + the prompt
#   ... your agent works in database "run1" at http://localhost:8069
#       (admin / admin, web pages or XML-RPC) ...
python -m ledgergym_sample.cli grade pay-run-s7-1 --db run1
```

`python -m ledgergym_sample.cli selftest` checks the graders: on every task,
doing nothing must score 0, the reference solution must score 1, and a typical
careless mistake must score 0.

## Run it with verifiers

The package is also a [verifiers](https://github.com/PrimeIntellect-ai/verifiers)
v1 environment. The agent gets two tools: `odoo`, which calls any Odoo method,
and `submit_answer`. The reward is the score above.

```bash
uv pip install -e .
python -m ledgergym_sample.cli setup
vf-validate ledgergym-sample --runtime.type subprocess     # graders and reference solutions, no model
vf-run ledgergym-sample -n 5 -m YOUR_MODEL \
  --env.agent.harness.id null --env.agent.runtime.type subprocess
```

Models are called through Prime Inference by default. For another
OpenAI-compatible endpoint, add `--client.base-url URL --client.api-key-var NAME`.
A rollout that fails partway leaves its copy of the company behind:
`python -m ledgergym_sample.cli clean` drops those.

Odoo runs in Docker on your machine, so the environment needs Docker where the
evaluation runs. It isn't set up for hosted training.

## Limits

- The tasks, the reference solutions and the ground truth are all public here.
  Use this sample to try the format, not to report held-out scores.
- The agent logs in to Odoo as administrator and can write to fields a real
  clerk couldn't. The graders check the underlying entries, so marking a bill
  "paid" without a payment scores nothing, but treat the sample as untested
  against a determined cheater.
- The default database password is `admin`. The ports are bound to localhost:
  keep it that way.

## License

[Apache 2.0](LICENSE) for everything in this repository. Odoo and Postgres are
downloaded as their own Docker images under their own licenses.
