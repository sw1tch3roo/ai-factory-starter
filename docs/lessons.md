# Checks for a new factory

Start with a short local run on synthetic data. The dispatcher defines the steps and where they stop. The agent receives a bounded task and returns a proposal. The owner controls the decision and keeps the control cases with the independent check. Add the queue, agent isolation, CI checks, and reconciliation with external systems when you integrate them.

## Before the first result

- Write down the expected result. Use a private temporary directory and a minimal environment to run two versions of the same example. A valid proposal should pass and receive a decision to accept it. A proposal with one deliberate defect should be rejected with a reason. Keep the outcome and the record of completed stages for both runs.
- Keep incomplete reads separate from empty results. Use a source that returns an empty list, one that stalls after it starts responding, and one that returns records a filter correctly excludes. Confirm the empty result, mark the stalled read as incomplete and continue reading other sources, and record why the filter excluded the records. Record the stage, reason, spend, and age for each task and attempt.
- Verify the test environment. Record tool versions, the working directory, launch settings, and required system libraries where the check runs. A GUI, terminal, and CI runner can pick up different tools. Use a synthetic repository with a self-contained nested npm package and one known failing check. Investigate a wrong directory, an unsupported test declaration, a different Go version, a missing native library, a timeout, skipped tests, or zero tests. A test must run and fail as expected to reproduce the defect. If the current version already passes the scenario, check whether the defect was fixed.

## Before the first agent call

- Restrict what the agent can access and verify its proposal independently. A written task cannot enforce access boundaries by itself. With a local stub, pass the smallest sanitized input and try a proposal that replaces a control test or asks the system to execute a command from the input. Check that it is rejected and the original criteria hold. Give an integrated agent a temporary directory, minimal environment, and only the permissions it needs. Keep secrets and raw logs out of its inputs. Keep the verification process and control cases outside its access.
- Check the budget before sending a request. Longer context, an uncertain cache hit, and retries after timeouts can change the cost. Test a request that just fits the remaining budget with a cache hit. If the cache state is unknown, count the full input. A hard budget blocks the call if the transport cannot cap output and you cannot establish an upper cost bound. Record measured usage, confirmed charges, and reservations separately. Keep the reservation until an unknown charge is reconciled. Verify the account, model approval, and permission to publish separately.

## Before network access

- Check eligibility before ranking. A high rank or an unassigned issue does not grant permission to act. A popular project may meet eligibility criteria despite several open PRs, a different build format, or a filter that does not recognize its tool name. Test with such a project, two related entries, and incomplete duplicate-search results. Check the specific source for a matching profile and an open invitation to act. Treat related entries as one piece of work even if a third-party filter missed the connection. Defer publication while the duplicate check is incomplete.
- Check current permission. Project policy, external rules, and the owner's latest valid decision apply regardless of rank. Use two inputs with the same request, one outside a log block and one inside it. The first may grant permission if its conditions are met. Quoted text, code in a list item, or a request with unmet conditions grants none. Add a later prohibition and check that a final permission check before acting respects it.
- Reconcile an external result before retrying. An installation or publication can finish before the caller sees a timeout. Before calling, record the intent, target, operation ID, and expected version. Have a stub create a record and drop its response. On recovery, find the record by target, ID, and version, then update local status without issuing a second write. Keep an unknown outcome pending reconciliation. A review reply, publication, and merge each require a separate decision.

## Before automatic runs or release

- Check the queue, quota, and stop controls. On a stub, suspend launches when a quota is exhausted. Allow a bounded retry after a temporary read failure, using a fresh reading and the same intent. Start two contenders for one task after a failure, then test Stop and manual pause during parallel work. Check that only one owner holds the task and that the previous run and its scheduled retries are canceled. Test emergency stop while workers are still busy.
- Check the worker, permissions, and data. Open the dashboard with the worker stopped and check that it shows how overdue the last successful run is. Check Viewer and Operator separately. Verify publication mode and service account permissions for automatic runs. Before a migration, restore a verified backup to a temporary database and compare keys, row counts, and contents. Add a transaction after the snapshot and test how you would keep or recover it. Replacing files alone cannot roll back a transaction.
- Rehearse repairs and rollbacks. Record the active version and the change you verified. In a synthetic setup, switch from A to B and back and run the control task after each switch. Interrupt the run after writing the result and before updating status. After recovery, check that status agrees with the recorded result. The owner makes the release decision against criteria set in advance. The worker cannot relax them.

## Turn an incident into a regression test

Save the smallest synthetic input that reproduces the failure. Confirm that it catches the old defect and fills the gap in the existing checks. Run it on the fix along with a nearby case that already works. Before measuring, fix the inputs, full observation windows, time and call limits, and rules for cache and charge accounting. Compare usable unique results, duplicates, and unfinished work under the same budget.

### Example

In a simulated publication, the system created the record and lost the response. The worker treated the timeout as proof that the write had not happened and retried, creating a duplicate.

The stub stores a record for a target, ID, and version and then returns a timeout. The old version leaves two rows. The fix finds the first row and settles the operation. A normal response also leaves one row.

Run the same ten cases in each full 30-second window and drop the response in four of them. Both windows allow 14 calls to the stub, including reconciliation. In this illustrative measurement, unique usable results rise from 6 to 10, duplicates fall from 4 to 0, and both runs leave zero operations unfinished.
