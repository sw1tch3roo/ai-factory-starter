const prerequisites = {
    approved_node_bundles_required: "Ask the host administrator to register both approved Node.js and npm bundles.",
    unapproved_node_bundle: "The registered tools do not match the approved bundles. Ask the host administrator to check both paths.",
    macos_arm64_seatbelt_required: "This exercise needs macOS on Apple silicon with Seatbelt.",
    node_python_312_required: "This exercise needs Python 3.12 or later on the local host.",
    node_adapter_not_approved: "The source does not match the approved Node migration adapter.",
    node_release_unavailable: "Ask the host administrator to select the approved Factory release.",
    node_check_unavailable: "The host could not check the registered tools. Ask the host administrator to inspect the local diagnostics.",
};
const projectNames = {clean: "Clean upgrade", baseline: "Failing baseline", dependency: "Local dependency",
    boolean: "Removed Node API", current: "Already current", empty: "No test cases"};
const projectStates = {queued:"Queued", delivered:"In team inbox", already_delivered:"Delivered under an earlier plan",
    already_current:"Already current", baseline_failed:"Baseline failed", blocked_shared:"Shared check blocked",
    blocked_candidate:"Target check failed", blocked_no_executor:"No approved repair", blocked_review:"Independent review refused",
    empty_check:"Check did not run", review_required:"Independent review needed", approved:"Independently approved",
    staged:"Package prepared", review:"Ready for independent review", retry_required:"Delivery declined",
    isolated_scope_refused:"Project scope refused", delivery_conflict:"Receipt conflict", stale:"Earlier revision"};
const phaseNames = {starting:"Checking registered tools", awaiting_pair_decision:"Ready for your approval",
    pair_unavailable:"Pair unavailable", running:"Running checks", advanced:"Processing the next project",
    waiting:"Waiting for a check", waiting_for_receipt:"Awaiting an original receipt", pilot_blocked:"Pilot stopped",
    shared_failure:"Shared check stopped the wave", complete:"Exercise complete", revoked:"Campaign revoked",
    pair_rejected:"Campaign declined"};
export const nodeName = (id) => projectNames[id] || id;
export const nodeReason = (reason) => prerequisites[reason] || (reason ? String(reason).replaceAll("_", " ") : "");
const pair = (value) => value ? "Node.js " + value.node + " / npm " + value.npm : "Pair unconfirmed";
const teamName = (team) => ({"fixture-team-one":"Demo team one", "fixture-team-two":"Demo team two"})[team] || team;
const samePair = (left, right) => left && right && left.node === right.node && left.npm === right.npm;
const changes = {
    "util-is-boolean": "Replace the removed Node API",
    "local-dependency": "Update the local compatibility dependency",
    metadata: "Update the Node.js and npm requirements",
};
const operationOf = (item) => item.effect?.intent?.operation_id;
const stateLabel = (item) => projectStates[item.status] || nodeReason(item.status);
const section = (el, title) => {
    const block = el("section", undefined, "node-section");
    block.append(el("h2", title));
    return block;
};

export function createNodeSetup({el, button, available, dispatch, choose, factoryName}) {
    const selected = new Set();
    return function nodeSetup(root, catalogue, parent) {
        const spec = catalogue.adapters.find((item) => item.id === "node_migration");
        const intro = section(el, "Node.js and npm migration");
        intro.append(el("p", "Run the pilot first. Later waves check the projects you select. Verified packages go to demo team inboxes on this computer."));
        root.append(intro);
        if (!spec.available) {
            root.append(el("p", nodeReason(spec.reason) || "The host has not registered an approved tool pair.", "setup-status"));
        } else if (!parent) {
            root.append(el("p", "Choose an authorized host workspace before creating the exercise.", "setup-status"));
        } else {
            const form = el("form", undefined, "node-selection");
            const fieldset = el("fieldset");
            fieldset.append(el("legend", "Projects in this exercise"));
            const pilot = el("p", "Pilot: " + nodeName(spec.pilot) + " (included)");
            pilot.className = "muted";
            fieldset.append(pilot);
            for (const id of spec.projects) {
                if (id === spec.pilot) continue;
                const label = el("label", undefined, "node-choice");
                const input = el("input");
                input.type = "checkbox";
                input.id = "node-pick-" + id;
                input.checked = selected.has(id);
                input.addEventListener("change", () => input.checked ? selected.add(id) : selected.delete(id));
                label.append(input, el("span", nodeName(id)));
                fieldset.append(label);
            }
            const submit = button("Prepare exercise", null, {submit:true, primary:true, id:"node-create",
                disabled:!available("wizard_install_ready", parent)});
            form.append(fieldset, el("p", "Preparing the plan checks the registered tools. Delivery requires your approval.", "fine muted"), submit);
            form.addEventListener("submit", (event) => {
                event.preventDefault();
                if (submit.disabled) return;
                dispatch("wizard_install_ready", {adapter:spec.id, catalog:spec.catalog,
                    projects:[spec.pilot, ...[...selected].filter((id) => spec.projects.includes(id))]}, parent);
            });
            root.append(form);
        }
        if (catalogue.installations.length) {
            const list = section(el, "Your exercises");
            for (const row of catalogue.installations) {
                const active = row.status === "active" && !row.error;
                const item = el("div", undefined, "node-line");
                item.append(el("span", factoryName(row.id)));
                if (active) item.append(button("Open exercise", () => choose(row.id), {id:"node-open-" + row.id}));
                else item.append(el("span", row.error ? nodeReason(row.error) : row.status === "preparing" ?
                    "Preparation unconfirmed" : "Preparation failed", "muted"));
                list.append(item);
            }
            root.append(list);
        }
    };
}

export function createNodeWork({root, el, icon, title, state, available, dispatch, confirm}) {
    let signature = "";
    const inspected = new Map();
    const notices = new Map();

    function button(id, label, action, args, factory, prompt) {
        const node = el("button", label);
        node.type = "button";
        node.id = id;
        node.disabled = !available(action, factory);
        node.addEventListener("click", () => prompt ?
            confirm(factory, action, args, prompt) : dispatch(action, args, factory));
        return node;
    }

    function evidence(pkg, current) {
        const {plan, verification, reviewer, proposal} = pkg;
        const diff = proposal?.diff;
        const block = section(el, current === null ? "Verified package · current plan unknown" :
            current ? "Verified local package" : "Earlier verified package");
        block.classList.add("node-evidence");
        const heading = block.querySelector("h2");
        heading.id = "node-evidence-heading";
        heading.tabIndex = -1;
        block.append(el("h3", changes[proposal?.strategy] || "Checked migration package"),
            el("p", nodeName(plan.project.id) + " · Received by " + teamName(plan.project.team)),
            el("p", reviewer.decision === "approved" ?
                "The independent reviewer approved this packet. The local inbox recorded delivery." :
                "The independent reviewer refused this packet.", "muted"));
        const stages = el("ol", undefined, "node-checks");
        for (const [key, label] of [["base","Original tests"],["target_metadata_only","Tests on target"],
            ["target_after_fix","Tests after repair"]]) {
            const test = verification?.evidence?.[key];
            if (!test) continue;
            const step = el("li");
            const outcome = el("span", ({passed:"Passed",failed:"Failed",not_run:"Did not run"})[test.result] ||
                nodeReason(test.result), "status");
            outcome.dataset.tone = test.result === "passed" ? "good" : "warn";
            step.append(el("span", label), outcome);
            if (test.failure) step.append(el("small", changes[test.failure] || nodeReason(test.failure), "muted"));
            stages.append(step);
        }
        if (stages.childElementCount) block.append(stages);
        const details = el("details", undefined, "disclosure");
        details.id = "node-package-details";
        const summary = el("summary", "Patch, versions and receipt");
        summary.id = "node-package-details-summary";
        details.append(summary, el("p", pair(plan.project.base) + " to " + pair(plan.target.actual), "node-mono"),
            el("p", "Inbox: " + plan.project.team, "fine"));
        for (const [key,label] of [["base","Original tests"],["target_metadata_only","Tests on target"],
            ["target_after_fix","Tests after repair"]]) {
            const test = verification?.evidence?.[key];
            if (!test) continue;
            const cases = Object.entries(test.cases || {}).map(([name,passed]) => name + (passed ? " passed" : " failed"));
            if (test.reason) cases.push(test.reason);
            if (cases.length) details.append(el("p", label + " · " + cases.join(", "), "fine"));
        }
        if (typeof diff === "string" && diff) details.append(el("pre", diff, "packet-data"));
        if (pkg.intent?.operation_id) details.append(el("code", pkg.intent.operation_id));
        block.append(details);
        return block;
    }

    function render(factory, tracking, factoryLabel) {
        if (!factory) return;
        const pkg = inspected.get(factory.id);
        const message = notices.get(factory.id);
        const gate = ["node_approve","node_handoff","node_reconcile","node_retry","node_revoke"]
            .map((action) => available(action, factory));
        const stamp = JSON.stringify([factory, tracking, pkg?.intent?.operation_id, factoryLabel, message, gate]);
        if (stamp === signature) return;
        signature = stamp;
        const focus = root.contains(document.activeElement) && document.activeElement.id;
        const open = [...root.querySelectorAll("details[open][id]")].map((item) => item.id);
        root.replaceChildren();
        const {status, control, diagnostic, phase} = factory;
        const campaign = status?.campaign;
        const phaseLabel = control.revoked ? "Campaign revoked" : phaseNames[phase] || nodeReason(phase);
        if (state.textContent !== phaseLabel) state.textContent = phaseLabel;
        state.dataset.tone = control.revoked || diagnostic ? "warn" : phase === "complete" ? "good" : "quiet";
        if (message) root.append(el("p", message, "setup-status"));
        if (tracking?.action === "node_revoke" && !control.revoked) {
            root.append(el("p", tracking.status === "outcome_unknown" ?
                "Revocation is unconfirmed. Check the saved campaign state and original receipts." :
                "Revocation requested. The current pass can finish before it is saved.", "setup-status"));
        }
        if (diagnostic) root.append(el("p", nodeReason(diagnostic), "setup-status"));
        if (!campaign?.mirror?.last_usable && campaign?.mirror?.freshness !== "fresh" && factory.last_usable_publication) {
            const last = factory.last_usable_publication;
            root.append(el("p", "Last usable mirror · " + last.provider + " · publication " + last.sequence + " · " +
                last.observed_on, "fine muted"));
        }
        if (campaign?.blockers?.length) {
            const blocked = section(el, "Work cannot start");
            for (const reason of campaign.blockers) blocked.append(el("p", nodeReason(reason)));
            root.append(blocked);
        }
        const targetPair = campaign?.releases?.target?.actual;
        const scope = campaign?.scope || [];
        const changing = scope.filter((item) => !samePair(item.base, targetPair));
        if (targetPair) {
            const plan = section(el, "Migration plan");
            const grid = el("div", undefined, "node-plan");
            const context = el("div", undefined, "node-plan-context");
            const pairs = el("div", undefined, "node-pairs");
            const from = el("div");
            from.append(el("span", "From", "fine muted"));
            const origins = [...new Set(changing.map((item) => pair(item.base)))];
            if (!origins.length) from.append(el("p", scope.length ? "All projects on target" : "Baseline unconfirmed"));
            for (const base of origins) from.append(el("p", base, "node-mono"));
            const to = el("div", undefined, "node-target");
            to.append(el("span", "Target", "fine muted"), el("strong", pair(targetPair), "node-mono"));
            pairs.append(from, icon("route-switch"), to);
            context.append(pairs);
            if (scope.length) {
                const pilot = scope.find((item) => item.pilot);
                const teams = [...new Set(scope.map((item) => teamName(item.team)))];
                const facts = el("dl", undefined, "node-plan-facts");
                const onTarget = scope.length - changing.length;
                const projectCount = scope.length + (scope.length === 1 ? " project to check" : " projects to check") +
                    (onTarget ? ", including " + onTarget + " already on the target pair" : "");
                for (const [label,value] of [
                    ["Projects", projectCount],
                    ["Pilot", pilot && nodeName(pilot.id) + " · " + teamName(pilot.team)],
                    ["Possible recipients", teams.join(", ")],
                ]) if (value) facts.append(el("dt",label),el("dd",value));
                context.append(facts);
            }
            const mirror = campaign.mirror;
            if (mirror) {
                const publication = mirror.freshness === "fresh" ? mirror : mirror.last_usable;
                const details = el("details", undefined, "disclosure node-mirror");
                details.id = "node-mirror";
                const summary = el("summary", "Release mirror · " + mirror.freshness);
                summary.id = "node-mirror-summary";
                details.append(summary);
                if (publication) details.append(el("p", publication.provider + " · Publication " + publication.sequence +
                    " · " + publication.observed_on, "fine muted"));
                if (publication?.hashes) {
                    for (const [name, hash] of Object.entries(publication.hashes)) {
                        const entry = el("p", name + " ", "fine");
                        entry.append(el("code", hash));
                        details.append(entry);
                    }
                }
                context.append(details);
            }
            const unavailable = campaign.releases.latest_catalog_lts_without_tool || [];
            if (unavailable.length) context.append(el("p", "Catalogue only: Node.js " + unavailable.join(", ") +
                (unavailable.length === 1 ? " has no approved local bundle." : " have no approved local bundles."), "fine node-catalogue-note"));
            grid.append(context);
            if (phase === "awaiting_pair_decision" && campaign.id && !campaign.decision && !control.revoked &&
                    !campaign.blockers?.length) {
                const decision = el("div", undefined, "node-decision");
                const approval = button("node-approve", "Review and approve", "node_approve", {campaign:campaign.id}, factory, {
                    title:"Approve migration plan?",
                    copy:"Approval starts the pilot.",
                    scope:scope.map((item) => nodeName(item.id) + " · " + teamName(item.team)),
                    sourcePairs:origins,
                    targetPair:pair(targetPair),
                });
                approval.className = "primary";
                decision.append(el("h3", "Owner approval"), el("p", "Confirm this scope before the host starts the pilot."), approval);
                grid.append(decision);
            } else if (campaign.decision?.value === "approved") {
                context.append(el("p", "Approval recorded for this plan.", "fine muted"));
            }
            plan.append(grid);
            root.append(plan);
        }
        const operations = factory.operations || status;
        const pending = operations?.pending_receipts || [];
        const receipts = operations?.local_operations || [];
        if (pkg) {
            const current = status?.waves.length ? status.waves.flat().some((item) =>
                item.status === "delivered" && operationOf(item) === pkg.intent.operation_id) : null;
            root.append(evidence(pkg, current));
        }
        if (status?.waves.length) {
            const work = section(el, "Projects and waves");
            const entries = status.waves.flat();
            const delivered = entries.filter((item) => item.status === "delivered").length;
            const review = entries.filter((item) => ["review","review_required"].includes(item.status)).length;
            const updates = [
                delivered && delivered + " delivered",
                review && review + " awaiting independent review",
                pending.length && pending.length + (pending.length === 1 ? " unconfirmed receipt" : " unconfirmed receipts"),
            ].filter(Boolean);
            const next = ({
                awaiting_pair_decision: "Approve the plan to start the pilot.",
                starting: "Waiting for the registered tools.",
                complete: "No packages were delivered for this plan.",
                revoked: "No packages were delivered before revocation.",
            })[phase];
            work.append(el("p", updates.join(" · ") || next || phaseLabel, "muted node-mono"));
            const spent = status.usage?.spent;
            const unconfirmed = status.usage?.pending;
            if (spent == null) work.append(el("p", "Model usage unavailable.", "fine"));
            else if (spent) work.append(el("p", "Model handoffs recorded: " + spent + ".", "fine"));
            if (unconfirmed) work.append(el("p", "Model usage awaits confirmation: " + unconfirmed + ".", "fine"));
            const metrics = el("details", undefined, "disclosure node-progress-detail");
            metrics.id = "node-progress-detail";
            const summary = el("summary", "Progress details");
            summary.id = "node-progress-summary";
            metrics.append(summary, el("p", delivered + " delivered · " + review + " awaiting independent review · " +
                pending.length + " unconfirmed receipts", "fine muted"));
            if (spent != null) metrics.append(el("p", "Model handoffs recorded: " + spent + ".", "fine muted"));
            work.append(metrics);
            const projects = new Map(scope.map((item) => [item.id,item]));
            const columns = el("div", undefined, "node-columns fine muted");
            columns.setAttribute("aria-hidden", "true");
            for (const name of ["Project","Version change","Recipient","Status"]) columns.append(el("span",name));
            work.append(columns);
            status.waves.forEach((wave, index) => {
                const group = el("section", undefined, "node-wave");
                const settled = wave.every((item) => ["delivered","already_delivered","already_current"].includes(item.status));
                const label = index ? "Wave " + index : "Pilot";
                const refused = wave.some((item) => ["baseline_failed","blocked_review","empty_check","isolated_scope_refused"].includes(item.status));
                group.append(el("h3", label + (settled ? " · settled" : refused ? " · includes a refusal" : "")));
                for (const item of wave) {
                    const row = el("article", undefined, "node-project");
                    const source = projects.get(item.project);
                    const label = el("h4", nodeName(item.project));
                    const shift = el("div", undefined, "node-project-pair");
                    shift.append(el("span", "Version change", "node-field-label"));
                    if (samePair(source?.base, targetPair)) shift.append(el("span", "Matches target pair"));
                    else if (source?.base && targetPair) {
                        shift.append(el("span", pair(source.base)), el("span", "to " + pair(targetPair)));
                    } else shift.append(el("span", pair(source?.base)));
                    const recipient = el("div");
                    recipient.append(el("span", "Recipient", "node-field-label"), el("span", teamName(source?.team) || "Unconfirmed"));
                    const outcome = el("div", undefined, "node-outcome");
                    const statusChip = el("span", stateLabel(item), "status");
                    statusChip.dataset.tone = item.status === "delivered" ? "good" :
                        /blocked|refused|conflict|retry_required|baseline_failed|empty_check/.test(item.status) ? "warn" : "quiet";
                    outcome.append(statusChip);
                    if (item.reason) outcome.append(el("p", nodeReason(item.reason), "fine"));
                    if (item.failure) outcome.append(el("p", "Check failed · " + nodeReason(item.failure), "fine"));
                    if (item.report?.outcome) outcome.append(el("p", "Offline check · " + nodeReason(item.report.outcome), "fine muted"));
                    row.append(label, shift, recipient, outcome);
                    const op = operationOf(item);
                    const actions = el("div", undefined, "buttons");
                    if (op && ["delivered","already_delivered"].includes(item.status)) {
                        actions.append(button("node-package-" + item.project, "View package", "node_handoff", {operation:op}, factory));
                    }
                    if (!control.revoked && campaign?.decision?.value === "approved" && !pending.length && item.task) {
                        const args = {campaign:campaign.id, task:item.task};
                        if (item.status === "review_required" && item.recheckable && item.packet_hash) {
                            actions.append(button("node-recheck-" + item.project, "Request fresh independent check", "node_retry",
                                {...args, packet_hash:item.packet_hash}, factory,
                                {title:"Request a fresh review?", copy:"Restore the exact previously checked files first. The independent reviewer must check the new packet. The earlier refusal remains recorded."}));
                        } else if (item.status === "retry_required" && op && item.effect?.receipt?.outcome === "not_applied") {
                            actions.append(button("node-retry-" + item.project, "Retry declined delivery", "node_retry",
                                {...args, operation:op}, factory,
                                {title:"Retry the declined delivery?", copy:"Only this declined operation is eligible. Fresh verification and independent review are still required."}));
                        } else if (item.status === "blocked_shared") {
                            actions.append(button("node-retry-" + item.project, "Retry recorded check", "node_retry", args, factory,
                                {title:"Retry the recorded check?", copy:"Fix the recorded cause before retrying. The host checks that this task still belongs to the approved campaign."}));
                        }
                    }
                    if (actions.childElementCount) outcome.append(actions);
                    group.append(row);
                }
                work.append(group);
            });
            root.append(work);
        }
        if (pending.length || receipts.length || control.revocation?.in_flight || factory.campaign_binding && !control.revoked) {
            const history = section(el, "Receipts and recovery");
            history.append(el("p", receipts.length + " accepted by this exercise’s local inbox. Inbox acceptance makes no repository change.", "muted"));
            const pass = control.revocation?.in_flight;
            if (pass?.status === "outcome_unknown") history.append(el("p", "The overlapping pass has an unknown outcome. Check the original receipts."));
            for (const op of pass?.accepted_operations || []) history.append(el("p", "Accepted before revocation · " + op, "fine node-mono"));
            for (const op of pass?.pending_operations || []) history.append(el("p", "Awaiting an original receipt at revocation · " + op, "fine node-mono"));
            for (const intent of pending) {
                const line = el("div", undefined, "node-line");
                line.append(el("code", intent.operation_id), button("node-reconcile-" + intent.operation_id, "Check original receipt",
                    "node_reconcile", {task:intent.task_id, operation:intent.operation_id}, factory));
                history.append(line);
            }
            if (receipts.length) {
                const details = el("details", undefined, "disclosure");
                details.id = "node-history";
                const summary = el("summary", "All local packages");
                summary.id = "node-history-summary";
                details.append(summary);
                for (const op of receipts) {
                    const line = el("div", undefined, "node-line");
                    line.append(el("code", op), button("node-receipt-" + op, "View package", "node_handoff", {operation:op}, factory));
                    details.append(line);
                }
                history.append(details);
            }
            if (factory.campaign_binding && !control.revoked && (campaign?.decision?.value === "approved" || diagnostic)) {
                history.append(button("node-revoke", "Revoke campaign", "node_revoke", {campaign:factory.campaign_binding}, factory, {
                    title:"Revoke this migration campaign?", danger:true,
                    copy:"A pass already running can finish. The host stops future work after it records the revocation. Existing receipts remain available.",
                }));
            }
            root.append(history);
        }
        for (const id of open) document.getElementById(id)?.setAttribute("open", "");
        if (focus && !document.activeElement?.closest("dialog")) {
            const target = document.getElementById(focus);
            (target && !target.disabled ? target : title).focus({preventScroll:true});
        }
    }

    return {render, outcome(receipt) {
        if (receipt.status !== "succeeded") return;
        if (receipt.action === "node_handoff" && receipt.result?.intent) {
            inspected.set(receipt.installation, receipt.result);
        }
        if (receipt.action === "node_retry") notices.set(receipt.installation,
            receipt.result?.status === "recheck_scheduled" ? "New independent check scheduled. Follow the wave for its outcome." :
                "Retry accepted. Follow the project for the next check.");
        if (receipt.action === "node_reconcile") notices.set(receipt.installation,
            "Original receipt checked. See the updated project and receipt history.");
    }, clear() {
        inspected.clear();
        notices.clear();
        signature = "";
        root.replaceChildren();
    }};
}
