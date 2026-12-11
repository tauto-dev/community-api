# Surveys

A play can carry a **survey**: questions asked when someone runs it. Each
answer becomes an extra variable of the run.

| Type | Answer | Bounds (`min` / `max`) |
|---|---|---|
| `text` | a string | length |
| `number` | an int or a float | value |
| `choice` | one of `choices` | none |
| `secret` | a string, stored encrypted | length |

A question also has `variable` (an Ansible identifier), `label`, `description`,
`required` and `default` (not for a secret). The code is in
`tenant/services/survey.py`.

## Saving a survey

The play form posts the survey as JSON in its `survey` field. An empty field
means no survey. `parse_survey` checks each question and turns a bad one into a
422: duplicate variables, a choice without choices, a default outside the
bounds, more than 50 questions.

## Answering it

A launch sends answers in `RunOverrides.survey_answers`, a map from variable to
answer. The same map works for a run, a rerun and a schedule.

- `survey_vars` checks the answers against the play's survey **as it is now**,
  the same way launch locks are read from the live play. A missing required
  answer, an unknown variable, a wrong type, or a value outside the bounds or
  the choices is a 422.
- An empty answer gets the question's default. An optional question with
  neither sets nothing, so the playbook's own default applies.
- Survey answers are not a launch option a play can lock: the survey itself
  says what a launch may set.

## Saved launches (workflow steps, schedules)

Workflow play steps and play schedules store their answers, so an unattended
run needs nobody to answer. Two rules keep them working when the play's survey
changes (`tenant/services/survey_impact.py`):

- **A removed question breaks nothing.** Replaying a stored launch
  (`load_overrides(..., survey=play.survey)`: workflow step, schedule, rerun)
  drops answers to questions the play no longer has. A launch typed now still
  refuses an unknown answer.
- **Any other break is answered when the play is saved.** A new required
  question without a default, or a changed one, would leave stored launches
  unable to start. `POST /plays/{name}/survey-impact` (read-only) lists them for
  a draft survey; the play form asks their answers in a modal and sends them in
  `launch_answers` (a JSON list of `{kind, name, step, survey_answers}`). The
  save stores them (secrets sealed, a masked one kept), then refuses with a 422
  `{"message", "launches": [...]}` while any stored launch would still fail,
  and nothing is saved. Answering a workflow step needs `workflows: w`; play
  schedules already fall under the play's own permission. A caller without
  `workflows: r` sees a broken step as "A workflow", without its name, step or
  answers.

## In the pod

The answers go in a Secret, `{job}-survey`, mounted at
`/home/ansible/survey/survey.yml`. They are never put in the env ConfigMap. The
run passes `-e @survey/survey.yml` last, after the play's and the launch's
extra vars, so a survey answer wins over every other variable. Cleanup deletes
the Secret with the run's other Secrets.

## Secret answers at rest

A secret answer is stored as `{"$sealed": "<token>"}`, encrypted with the
namespace's data key (`cipher_for_session`). This applies everywhere a launch is
kept:

- `Run.launch_overrides`, so a rerun replays the secret;
- `Schedule.overrides`, so a scheduled run has it.

Responses mask it as `••••••••`. Saving a schedule with the masked value sent
back keeps the stored secret (`keep_masked`). A masked value sent as a launch
answer is refused: the person has to type the secret again.

A forged `{"$sealed": …}` in a request is refused: `survey_vars` only accepts
strings and numbers. Only stored launches are ever unsealed.

## Limits

- Ansible itself can still print an answer if a task logs it. Use `no_log` on
  tasks that handle secret answers, as with any secret variable.
