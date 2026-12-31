import {createOSSSetup} from "/oss-work.js";
import {createNodeSetup} from "/node-work.js";

const sources = {task: "Task preference", role: "Role preference", installation: "Factory preference",
    configured: "Registered default", session: "Session model", explicit: "Selected for this turn"};

export function routeSource(source) {
    return sources[source] || "Approved route";
}

export function routeName(route) {
    if (!route) return "No approved model";
    const name = route.provider === "demo" || route.model === "starter-demo" ? "Scripted Starter demo" :
        route.model === "starter:local" ? "Starter local model" : route.model.replace(/:local$/, " (local)");
    return name + (route.reasoning ? " · " + route.reasoning + " reasoning" : "");
}

const names = {starter: "Routing starter", amount_rule: "Amount review rule"};
const stages = {draft: "Draft", starting: "Preparing the trial", running: "Trial running",
    failed: "Trial failed", checked: "Verified", approved: "Approved to install", active: "Installed"};
const rights = {one_reserved_handoff_per_turn: "Reserve one handoff per turn",
    bounded_amount_data: "Read and classify the supplied amount", starter_routing_data: "Read the starter routing data",
    local_model: "Use the selected local model"};

export function revealLongSelectValue(select) {
    const preview = document.createElement("p");
    preview.className = "select-value fine muted";
    preview.setAttribute("aria-hidden", "true"); // The native select already announces its value.
    preview.hidden = true;
    select.after(preview);
    const measure = document.createElement("canvas").getContext("2d");
    const update = () => {
        const label = select.selectedOptions[0]?.label || "";
        const style = getComputedStyle(select);
        measure.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const padding = parseFloat(style.paddingInlineStart) + parseFloat(style.paddingInlineEnd);
        const arrow = Math.max(16, parseFloat(style.fontSize));
        preview.hidden = measure.measureText(label).width + padding + arrow <= select.clientWidth;
        preview.textContent = preview.hidden ? "" : label;
    };
    select.addEventListener("focus", update);
    select.addEventListener("input", update);
}

export function createWizard({el, root, available, dispatch, details, choose, icon, roleName, factoryName}) {
    const storageKey = "switchyard-wizard-draft";
    let selected = sessionStorage.getItem(storageKey);
    let templateId = "";
    let signature = "";
    let recent;
    let editor;
    let adapter = "starter";
    const nodeSetup = createNodeSetup({el, button, available, dispatch, choose, factoryName});
    const ossSetup = createOSSSetup({el, available, dispatch, choose, factoryName});

    function selectDraft(id) {
        selected = id;
        editor = null;
        if (id) sessionStorage.setItem(storageKey, id);
        else sessionStorage.removeItem(storageKey);
        signature = "";
        if (recent) render(...recent);
    }

    function button(label, listener, {submit, disabled, primary, id} = {}) {
        const node = el("button", label);
        node.type = submit ? "submit" : "button";
        node.disabled = Boolean(disabled);
        if (primary) node.className = "primary";
        if (id) node.id = id;
        if (listener) node.addEventListener("click", listener);
        return node;
    }

    function control(id, label, choices, value, type = "text") {
        const wrap = el("div", undefined, "setup-field");
        const caption = el("label", label);
        caption.htmlFor = id;
        const input = el(choices ? "select" : "input");
        input.id = id;
        input.required = true;
        if (choices) input.append(...choices.map(([key, name]) => new Option(name, key)));
        else input.type = type;
        if (value !== undefined) input.value = value;
        wrap.append(caption, input);
        return {wrap, input};
    }

    function transport(status) {
        return ({completed: "The executor completed its reply.", discarded: "The late reply was discarded.",
            delivery_unknown: "Delivery is unconfirmed.", failed: "The executor did not complete the trial.",
            interrupted: "The trial was interrupted.", not_admitted: "The trial was never admitted."})[status] ||
            "The service is checking trial delivery.";
    }

    function proofCard(row, template) {
        const card = el("section", undefined, "setup-proof");
        card.dataset.outcome = row.stage === "failed" ? "failed" : "verified";
        const pane = el("div", undefined, "setup-observation");
        const access = el("div", undefined, "setup-access");
        const proof = row.proof;
        const seen = proof || row.failure;
        const evidence = seen?.evidence || {};
        const topic = evidence.topic === "return" ? "Return requests" :
            evidence.topic ? evidence.topic[0].toUpperCase() + evidence.topic.slice(1) + " requests" : "Routing table";
        pane.append(el("h2", row.stage === "failed" ? "Trial needs a change" :
            row.adapter === "starter" ? topic : "Verified amount rule"));
        if (row.adapter === "amount_rule") {
            const {threshold, example} = row.requirements;
            const metric = el("p", undefined, "setup-rule");
            metric.append(el("span", "Review at or above"), el("strong", threshold.toLocaleString()));
            pane.append(metric, el("p", "Example: " + example.amount + " gives " + example.result + "."));
            const observations = el("dl");
            for (const [label, result] of [["Example", evidence.positive], ["Hidden amounts", evidence.hidden], ["Allowed rule", evidence.schema]]) {
                const outcome = el("dd", result === true ? "Passed" : result === false ? "Failed" : "No result");
                if (typeof result === "boolean") outcome.dataset.pass = result;
                observations.append(el("dt", label), outcome);
            }
            if (evidence.coverage) observations.append(el("dt", "Coverage"), el("dd", evidence.coverage.toLocaleString() + " hidden amounts"));
            pane.append(observations);
        } else if (evidence.before !== undefined) {
            const comparison = el("div", undefined, "evidence-route");
            const before = el("p", undefined, "evidence-queue");
            before.append(el("span", "Before"), el("strong", evidence.before));
            const after = el("p", undefined, "evidence-queue");
            after.dataset.result = "";
            after.append(el("span", "After"), el("strong", evidence.after));
            comparison.append(before, icon("route-switch"), after);
            pane.append(comparison, el("p", evidence.other_routes_preserved ? "Other routes stayed the same." : "See the recorded check below."));
        }
        if (row.stage === "failed" && seen?.transport) pane.append(el("p", transport(seen.transport.status), "fine muted"));
        const receipt = seen?.receipt;
        const selected = proof?.selected && routeName(proof.selected);
        const confirmed = proof?.confirmed && routeName({...proof.selected, ...proof.confirmed});
        if (selected) pane.append(el("p", confirmed === selected ? "Confirmed model · " + confirmed :
            "Selected " + selected + (confirmed ? " · Confirmed " + confirmed : " · Unconfirmed"), "fine muted"));
        if (receipt) pane.append(el("p", "Recorded spend · " + (receipt.spent ?? "unknown") + " " +
            (receipt.spent === 1 ? "handoff" : "handoffs") +
            (proof?.reservation ? " of " + proof.reservation.reserved + " reserved" : ""), "fine muted"));
        const list = el("ul", undefined, "setup-rights");
        for (const right of row.rights || []) list.append(el("li", rights[right] || right));
        access.append(el("h3", "Requested access"), list);
        const bindings = el("table", undefined, "setup-bindings");
        bindings.setAttribute("role", "table");
        const head = bindings.createTHead();
        head.setAttribute("role", "rowgroup");
        const columns = head.insertRow();
        columns.setAttribute("role", "row");
        for (const label of ["Role", "Model"]) {
            const header = el("th", label);
            header.scope = "col";
            header.setAttribute("role", "columnheader");
            columns.append(header);
        }
        const registry = bindings.createTBody();
        registry.setAttribute("role", "rowgroup");
        const roles = ["generator", "author", "reviewer"];
        for (const role of roles.filter((name) => Object.hasOwn(row.routes, name))) {
            const route = template.route_options[row.routes[role]];
            const roleRow = registry.insertRow();
            roleRow.setAttribute("role", "row");
            const label = el("th", roleName(role));
            const model = el("td", route ? routeName(route) : "Unavailable route");
            label.scope = "row";
            label.setAttribute("role", "rowheader");
            model.setAttribute("role", "cell");
            roleRow.append(label, model);
        }
        access.append(bindings);
        const disclosure = el("details", undefined, "disclosure");
        disclosure.append(el("summary", "Exact evidence and consent"));
        if (proof?.source) disclosure.append(el("pre", row.adapter === "starter" ?
            Object.entries(proof.source).map(([k,v]) => k + ": " + v).join("\n") :
            "Operation: " + proof.source.operation + "\nThreshold: " + proof.source.threshold));
        for (const [label, value] of [["Release fingerprint", row.release_sha256], ["Trial packet", proof?.packet],
            ["Receipt request", receipt?.request_id], ["Exact consent", row.hash]]) {
            if (value) disclosure.append(el("p", label + " · " + value, "digest"));
        }
        if (proof?.usage) disclosure.append(el("p", "Observed tokens: " + (proof.usage.input_tokens ?? "—") +
            " input, " + (proof.usage.output_tokens ?? "—") + " output."));
        card.append(pane, access);
        if (proof?.product_files) {
            const files = el("section", undefined, "setup-files");
            files.append(el("h3", "Product files to create"),
                el("p", row.adapter === "starter" ? "The new factory starts from these template files. The trial’s routing change remains evidence." :
                    "The new factory creates this file with the verified amount rule.", "fine muted"));
            for (const file of proof.product_files) {
                const entry = el("details", undefined, "disclosure");
                entry.append(el("summary", file.path), el("pre", file.content));
                files.append(entry);
            }
            card.append(files);
        }
        card.append(disclosure);
        return card;
    }

    function draftForm({row, template, parent, ready, gate, capacity}) {
        const kind = row?.adapter || adapter;
        root.append(el("p", kind === "starter" ?
            "Test a routing candidate with one author. Installation creates a paused factory from the template files shown in the review." :
            "Flag integer amounts from 0 to 10,000 at or above a threshold. The example is public. A separate check covers every other amount. The rule cannot run scripts or request new access."));
        const form = el("form");
        form.id = "wizard-form";
        const grid = el("div", undefined, "setup-grid");
        const release = control("wizard-release", "Approved release", template.releases.map((id) => [id, id]), row?.release);
        grid.append(release.wrap);
        const options = Object.entries(template.route_options).map(([id, route]) => [id, routeName(route)]);
        const roles = kind === "starter" ? ["author"] : ["generator", "author", "reviewer"];
        const inputs = new Map();
        for (const role of roles) {
            const choice = control("wizard-" + role, role[0].toUpperCase() + role.slice(1) + " model", options, row?.routes[role]);
            if (!choice.input.value && options.length) choice.input.selectedIndex = 0;
            inputs.set(role, choice.input);
            grid.append(choice.wrap);
        }
        form.append(grid);
        let goal, threshold, amount, exampleResult;
        if (kind === "amount_rule") {
            goal = control("wizard-goal", "Goal for the generator", null, row?.requirements.goal);
            goal.input.maxLength = 300;
            threshold = control("wizard-threshold", "Threshold", null, row?.requirements.threshold, "number");
            threshold.input.min = "1";
            threshold.input.max = "10000";
            amount = control("wizard-example", "Example amount", null, row?.requirements.example.amount, "number");
            amount.input.min = "0";
            amount.input.max = "10000";
            exampleResult = control("wizard-example-result", "Expected example result",
                [["review","Review"],["pass","Pass"]], row?.requirements.example.result);
            form.append(goal.wrap, threshold.wrap, amount.wrap, exampleResult.wrap);
        }
        const hint = el("p", options.length ? "" : "No available offline routes. Restore access in Settings.", "fine muted");
        const action = row ? "wizard_edit" : "wizard_create";
        form.append(hint, button(row ? "Save new revision" : "Save draft", null,
            {disabled: !ready || !gate[action] || !options.length || (!row && !capacity.remaining),
                submit: true, primary: true, id: "wizard-save"}));
        form.addEventListener("submit", (event) => {
            event.preventDefault();
            const requirements = kind === "starter" ? {} : {goal: goal.input.value.trim(), threshold: threshold.input.valueAsNumber,
                example: {amount: amount.input.valueAsNumber, result: exampleResult.input.value}};
            if (kind === "amount_rule" && requirements.example.result !==
                (requirements.example.amount >= requirements.threshold ? "review" : "pass")) {
                hint.textContent = "The example does not match the threshold. Check the numbers or expected result.";
                exampleResult.input.focus();
                return;
            }
            dispatch(action, {release: release.input.value,
                routes: Object.fromEntries([...inputs].map(([role,input]) => [role,input.value])),
                requirements, ...(row ? {draft:row.id, revision:row.revision} : {adapter:kind})}, parent);
        });
        root.append(form);
    }

    function render(state, projects) {
        recent = [state, projects];
        const templates = state?.templates || [];
        const rows = state?.drafts || [];
        const row = rows.find((draft) => draft.id === selected);
        const template = templates.find((item) => item.id === (row?.template || templateId)) || templates[0];
        const parent = projects.find((item) => item.id === template?.id);
        const events = row?.address && row.trial ? details({installation: row.trial, session: row.address.session}) : [];
        const start = events.findLast(({data}) => data.type === "turn_started")?.data;
        const finished = events.findLast(({data}) => data.type === "turn_finished")?.data;
        const revoked = events.some(({data}) => data.type === "session_revoked");
        const node = !row && adapter === "node_migration";
        const oss = !row && adapter === "oss_contributor";
        const ready = parent && !parent.control.paused;
        const gate = Object.fromEntries(["resume","wizard_create","wizard_edit","wizard_trial","wizard_revoke","wizard_interrupt","wizard_check","wizard_approve","wizard_activate","wizard_install_ready"]
            .map((action) => [action, Boolean(parent && available(action, parent))]));
        const stamp = JSON.stringify([state, template?.id, selected, editor, adapter, ready, start, finished, revoked, gate]);
        if (signature === stamp) return;
        if (signature && root.contains(document.activeElement) && document.activeElement.closest("#wizard-form")
                && root.querySelector("#wizard-form") && !root.querySelector("#wizard-save").disabled) return;
        signature = stamp;
        const focusId = root.contains(document.activeElement) ? document.activeElement.id : "";
        const existingConsent = root.dataset.consent;
        const selectedConsent = root.querySelector("#wizard-consent")?.checked;
        root.replaceChildren();
        const header = el("header", undefined, "setup-toolbar");
        const title = el("h1", row?.stage === "active" ? factoryName(row.installation) :
            row ? names[row.adapter] : "Set up a factory");
        title.id = "wizard-heading";
        title.tabIndex = -1;
        const intro = el("div");
        intro.append(title);
        header.append(intro);
        root.append(header);
        if (!state || !template || !parent) {
            root.append(el("p", state ? "This service has no authorized setup templates." : "Loading setup templates."));
            return;
        }
        const choices = el("div", undefined, "setup-picker");
        const draftLabel = (draft) => draft.adapter === "amount_rule" ? "Amount rule · " + draft.requirements.threshold : "Routing draft";
        const picker = control("wizard-draft-picker", "Switch setup", [
            ["", "New setup"], ...rows.map((draft) => {
                const label = draftLabel(draft);
                const shared = rows.some((other) => other !== draft && draftLabel(other) === label);
                return [draft.id, shared ? label + " · " + draft.id.slice(-4) : label];
            })], row?.id || "");
        picker.input.addEventListener("change", () => selectDraft(picker.input.value));
        choices.append(picker.wrap, el("p", state.capacity.remaining + " of " + state.capacity.limit + " setup slots available.", "setup-capacity fine muted"));
        header.append(choices);
        revealLongSelectValue(picker.input);
        if (!ready && !node && !oss) root.append(el("p", "This template is paused. Allow work before starting a trial.", "setup-status"),
            button("Allow work on template", () => dispatch("resume", {}, parent), {disabled: !gate.resume, id: "wizard-resume"}));
        if (!row || editor === row.id) {
            if (!row && templates.length > 1) {
                const region = control("wizard-template", "Registered template", templates.map((item) => [item.id, factoryName(item.id)]), template.id);
                region.input.addEventListener("change", () => {
                    templateId = region.input.value;
                    signature = "";
                    render(state, projects);
                });
                root.append(region.wrap);
            }
            if (!row) {
                const nodeSpec = state.ready?.adapters.find((item) => item.id === "node_migration");
                const field = control("wizard-adapter", "Setup type", [...template.adapters.map((id) => [id, names[id]]),
                    ...(nodeSpec ? [[nodeSpec.id, nodeSpec.title]] : []),
                    ...(state.ready?.oss ? [[state.ready.oss.id, state.ready.oss.title]] : [])], adapter);
                field.input.addEventListener("change", () => {
                    adapter = field.input.value;
                    signature = "";
                    render(state, projects);
                    document.getElementById("wizard-adapter")?.focus();
                });
                root.append(field.wrap);
            }
            if (oss && state.ready?.oss) ossSetup(root, state.ready, parent);
            else if (node && state.ready) nodeSetup(root, state.ready,
                state.ready.templates.includes(parent.id) ? parent : null);
            else draftForm({row, template, parent, ready, gate, capacity: state.capacity});
        } else {
            const heading = el("p", "Revision " + row.revision, "fine muted");
            heading.id = "wizard-stage";
            heading.tabIndex = -1;
            const stageLine = el("div", undefined, "setup-stage");
            const stageName = el("span", stages[row.stage] || row.stage, "status");
            stageName.dataset.tone = ["checked", "approved", "active"].includes(row.stage) ? "good" :
                row.stage === "failed" ? "warn" : "quiet";
            stageLine.append(stageName, heading);
            intro.append(stageLine);
            if (row.adapter === "amount_rule") root.append(el("p", row.requirements.goal));
            if (row.unavailable) root.append(el("p", "The original trial profile cannot be restored. Check the registered connection."));
            const draft = {draft: row.id, revision: row.revision};
            const blocked = Object.values(row.routes).some((route) => !template.route_options[route]);
            const actions = el("div", undefined, "setup-actions");
            const add = (label, action, args, disabled = false, id = action, primary = false) => actions.append(button(label,
                () => dispatch(action, {...draft, ...args}, parent), {disabled: !ready || !gate[action] || disabled, id, primary}));
            if (row.stage === "active") {
                root.append(el("p", "The factory is installed. Open it, then explicitly allow work when ready."));
                actions.append(button("Open installed factory", () => choose(row.installation),
                    {primary: true, id: "wizard-open", disabled: !projects.some((item) => item.id === row.installation)}));
            } else {
                if (blocked) root.append(el("p", "A selected route is unavailable. Restore access before running, approving or installing."));
                if (row.stage === "draft") {
                    root.append(el("p", Object.entries(row.routes).map(([role, route]) => role + ": " +
                        (template.route_options[route] ? routeName(template.route_options[route]) : "Unavailable")).join(" · ")));
                    root.append(el("p", "The trial uses an isolated product and one reserved handoff."));
                    const permissions = el("ul", undefined, "setup-rights");
                    for (const right of row.rights) permissions.append(el("li", rights[right] || right));
                    root.append(el("h3", "Trial access"), permissions);
                    add("Run trial", "wizard_trial", {}, blocked, "wizard-run", true);
                }
                if (row.stage === "running" && row.address) {
                    root.append(el("p", finished ? transport(finished.data.status) : start ?
                        "Trial dispatched to " + routeName(start.data) + ". Waiting for its receipt." :
                        "Waiting for the trial to start.", "setup-status"));
                    if (revoked && !finished) root.append(el("p", "Trial access revoked. Waiting for the executor’s terminal report."));
                    if (start && !finished && !revoked) {
                        const address = {...row.address, turn: start.turn};
                        add("Revoke trial", "wizard_revoke", {address}, false, "wizard-revoke");
                        if (start.data.configured?.includes("interrupt")) add("Stop trial", "wizard_interrupt", {address}, false, "wizard-stop");
                        else root.append(el("p", "This connection cannot interrupt. Revocation discards a late reply and preserves recorded usage."));
                    }
                    add("Check trial result", "wizard_check", {}, !finished && Boolean(start) && !row.unavailable, "wizard-check", true);
                }
                if (["checked","approved","failed"].includes(row.stage)) root.append(proofCard(row, template));
                if (["draft","failed","checked","approved","starting"].includes(row.stage)) {
                    actions.append(button(row.stage === "failed" ? "Revise and retry" : "Edit draft", () => {
                        editor = row.id;
                        signature = "";
                        render(state, projects);
                    }, {disabled: !ready || !gate.wizard_edit, id: "wizard-edit"}));
                }
                const preview = Boolean(row.proof?.product_files);
                if (["checked", "approved"].includes(row.stage) && !preview) {
                    root.append(el("p", "Check this trial again to review its product files before approving installation."));
                    add("Check trial result", "wizard_check", {}, false, "wizard-check", true);
                }
                if (row.stage === "checked" && preview) {
                    const consent = el("label", undefined, "setup-consent");
                    const approve = el("input");
                    approve.type = "checkbox";
                    approve.id = "wizard-consent";
                    root.dataset.consent = row.hash;
                    approve.checked = Boolean(selectedConsent && existingConsent === row.hash);
                    consent.append(approve, el("span", row.adapter === "starter" ?
                        " I approve installing the template files and granting the access shown above. The checked candidate stays as trial evidence." :
                        " I approve installing the checked rule and granting the access shown above."));
                    root.append(consent);
                    add("Approve this revision", "wizard_approve", {hash: row.hash}, true, "wizard-approve", true);
                    const decision = actions.lastElementChild;
                    const updateConsent = () => decision.disabled = !approve.checked || !ready || !gate.wizard_approve || blocked;
                    approve.addEventListener("change", updateConsent);
                    updateConsent();
                }
                if (row.stage === "approved" && preview) {
                    root.append(el("p", row.activation?.status === "prepared" ?
                        "Installation was prepared. Continue with the same approval without rerunning the trial." :
                        "Installing creates a separate factory with work paused."));
                    add(row.activation?.status === "prepared" ? "Continue installation" : "Install paused factory",
                        "wizard_activate", {hash: row.approval}, blocked, "wizard-install", true);
                }
            }
            root.append(actions);
        }
        if (focusId) {
            const next = document.getElementById(focusId);
            (next && !next.disabled ? next : document.getElementById("wizard-stage") || picker.input).focus();
        }
    }
    return {render, outcome(result) {
        if (result.action === "wizard_install_ready") {
            signature = "";
            return;
        }
        if (result.status === "succeeded" && result.result?.id) {
            selectDraft(result.result.id);
            document.getElementById("wizard-stage")?.focus();
        }
    }, clear(forget) {
        recent = null;
        templateId = "";
        signature = "";
        editor = null;
        root.replaceChildren();
        if (forget) selectDraft(null);
    }};
}
