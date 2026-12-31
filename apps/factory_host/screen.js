import {createWizard, revealLongSelectValue, routeName, routeSource} from "/workflow.js";
import {createOSS, isOSSRead, ossText} from "/oss-work.js";
import {createNodeWork} from "/node-work.js";
import {Operations} from "/operations.js";

const $ = (id) => document.getElementById(id);
revealLongSelectValue($("installation"));
const key = (project, session = "") => project + "/" + session;
const terminal = new Set(["succeeded", "failed", "outcome_unknown", "not_admitted"]);
const storage = sessionStorage;
const launchScope = document.body.dataset.launchScope;
if (launchScope && storage.getItem("switchyard-launch") !== launchScope) {
    storage.clear();
    storage.setItem("switchyard-launch", launchScope);
}
try {
    localStorage.removeItem("factory-token");
} catch {
    // The bearer only uses tab storage.
}
const tokenKey = "factory-token";
const scopeKey = "switchyard-scope-v1";
let savedTheme = "system";
let savingTheme = false;
let recentSessions = [];
let demoScope;
const pendingDraftModel = (id) => "switchyard-draft-model-v1/" + id;
const drafts = new Map();
const threads = new Map();
const threadErrors = new Set();
let routeStates = [];
let wizardState;
let choiceVersion = "";
let wizard;
let nodeWork;
let ossWork;
let mobileResult = null;
let draftRevision = 0;
let historySize = 24;
let historyStart = null;
let focusAfterPair = false;
let lookupUnconfirmed = false;
const inspected = new Map();
const stopRequests = new Map();
const sessionEvents = new Map();
const content = new WeakMap();
const time = new Intl.DateTimeFormat(undefined, {hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"});
const groups = {working: "Working", decision: "Needs review", ready: "Open", finished: "Ended"};
const errors = {
    authentication_required: "Your connection expired or the service restarted. Pair again with its current code.",
    demo_unsupported: "The scripted demo supports the return routing exercise. Choose an approved executor for other tasks.",
    pairing_denied: "That pairing code is invalid, expired or used. Check the code from the local service.",
    stale_project: "Factory settings changed. Check the refreshed state before trying again.",
    draft_destination_changed: "The destination changed. Open a new session for the same task, role and executor.",
    draft_destination_occupied: "This session already has work or a draft. Choose a fresh session.",
    stale_task: "The task revision changed. Open the current goal and bind the session to it.",
    stale_address: "The session or turn changed. Check the latest activity before trying again.",
    stale_review: "This result is no longer current. Check the latest verification.",
    review_mismatch: "The check changed during review. Inspect the latest result before deciding again.",
    factory_paused: "Work is paused. Allow work in Settings to start a turn.",
    route_denied: "This role cannot use that route. Choose an approved model.",
    route_revoked: "The owner blocked this route. Restore access in Settings or select another model.",
    new_session_required: "This connection requires a separate session. Open one explicitly to continue.",
    model_unavailable: "The executor did not confirm this model. Try another approved route.",
    reviewer_proof_required: "Ask the independent reviewer to check this result before approving it.",
    draft_changed: "The saved draft changed before sending. Review its text and model, then try again.",
    draft_in_use: "This draft revision already has a send receipt. Check the original command before continuing.",
    draft_model_changed: "The draft’s model changed before sending. Choose a model for this draft.",
    stale_draft: "This setup changed. Reload the current revision before continuing.",
    wizard_trial_active: "The trial is still running. Wait for delivery or revoke the trial.",
    wizard_proof_required: "Check the trial before approving or installing this setup.",
    admission_deny: "This task cannot admit work. Check its goal in Settings.",
    admission_unknown: "Task admission is unconfirmed. Check the goal in Settings.",
    control_unavailable: "This route cannot stop the current turn. Watch for its terminal report.",
    turn_active: "A turn is still running. Wait for it to finish before changing the binding.",
    task_active: "Another session is working on this task. Wait for it to finish.",
    turn_capacity: "All live turn slots are in use. Wait for a turn to finish.",
    invalid_criterion: "Choose a supported queue for this topic.",
    role_denied: "This role cannot perform the action. Check its approved route and permissions.",
    operation_denied: "The owner policy does not permit this action. Check service configuration.",
    operation_window_open: "The original request might still arrive. Wait for the window to close.",
    command_queue_full: "The service has a full command queue. Check the original request status.",
    invalid_deadline: "The original delivery window has expired. Check and close that request.",
    command_conflict: "The original request does not match this ID. Check its recorded status.",
    command_closed: "This request ID was closed. Check its recorded status.",
    operation_binding_mismatch: "The command record disagrees with the saved request. Check the service before continuing.",
    previous_operation_unresolved: "Resolve the tracked command before sending another.",
    stale_campaign: "The campaign changed. Review the current pair, projects and recipients before deciding again.",
    campaign_binding_unavailable: "The host has no confirmed campaign to revoke. Check the exercise diagnostics.",
    unconfirmed_decline: "The original delivery has no confirmed decline. Check its receipt before trying again.",
    pending_operation_required: "This operation is no longer pending here. Read its latest receipt.",
    local_operation_not_found: "This exercise has no local package for that operation.",
    node_retry_unavailable: "This project cannot retry in the current wave. Check the recorded cause and pending receipts.",
    node_recheck_unavailable: "The exact earlier packet is no longer eligible for a fresh check. Review the wave and restore its checked files.",
    node_exercise_revoked: "The campaign is revoked. Existing packages and original receipts are still available.",
    adapter_changed: "Use the exact adapter that recorded this operation to reconcile its original receipt.",
    expired_operation: "The command expired before it could run. Check the current state.",
    release_requires_idle_pause: "Pause admissions and wait for sessions to finish before selecting a release.",
};
const actions = {
    wizard_install_ready: "Prepare migration exercise", node_approve:"Approve campaign", node_revoke:"Revoke campaign",
    node_handoff:"Read local package", node_reconcile:"Check original receipt", node_retry:"Request retry",
    pause: "Pause work", resume: "Allow work", open: "Open session", submit: "Send turn",
    wizard_revoke: "Revoke trial", wizard_interrupt: "Stop trial",
    interrupt: "Stop turn", route: "Change task", edit: "Save goal", inspect: "Inspect result",
    review: "Record decision", revoke: "Revoke session", close: "Close session", settings: "Save settings",
};
let token = storage.getItem(tokenKey);
let preference;
try {
    preference = JSON.parse(storage.getItem(scopeKey)) || {};
} catch {
    preference = {};
}
let factoryId = preference.factory || "";
let selectedId = preference.session || "";
let filter = groups[preference.filter] ? preference.filter : "all";
let view = ["settings", "wizard"].includes(preference.view) ? preference.view : "work";
let projectList = [];
let permissions = new Set();
let cursor = 0;
let synced = false;
let connection = token ? "Connecting…" : "Pairing required";
let notice = "";
let mobileDetail = preference.detail === true;
let composeKey = "";
let followLatest = true;
let modelKey = "";
let pending = false;
let pairedBefore = Boolean(token);
let pollTimer;
let polling = false;
let currentDialogMenu = false;
let dialogCommand;
let dialogTrigger;
let handled = "";
let snapshotAt = 0;

let operations = new Operations(storage, api);

async function api(path, body, method = "POST") {
    const credential = token;
    const headers = {};
    if (launchScope) headers["X-Switchyard-Launch"] = launchScope;
    if (credential && path !== "pair") {
        let proof = credential;
        if (launchScope) {
            const bytes = new TextEncoder().encode(launchScope + credential);
            const digest = await crypto.subtle.digest("SHA-256", bytes);
            proof = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
        }
        headers.Authorization = "Bearer " + proof;
    }
    const options = {headers, cache: "no-store", signal: AbortSignal.timeout(6500)};
    if (body !== undefined) {
        options.method = method;
        headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(body);
        if (path === "console/draft") options.keepalive = true;
    }
    const response = await fetch("/api/v1/" + path, options);
    const result = await response.json();
    if (!response.ok) {
        if (response.status === 401 && path !== "pair" && token === credential) {
            token = null;
            recentSessions = [];
            applyTheme("system");
            projectList = [];
            sessionEvents.clear();
            inspected.clear();
            threads.clear();
            threadErrors.clear();
            wizardState = null;
            nodeWork?.clear();
            ossWork?.clear();
            routeStates = [];
            choiceVersion = "";
            wizard?.clear(false);
            drafts.clear();
            activeCommand = null;
            operations.envelope = null;
            operations.result = null;
            handled = "";
            composeKey = "";
            $("message").value = "";
            for (const id of ["messages", "proof-evidence", "events", "milestones"]) {
                $(id).replaceChildren();
                content.delete($(id));
            }
            cursor = 0;
            synced = false;
            connection = "Pair again";
            stopRequests.clear();
            notice = "";
            text($("pair-feedback"), errors.authentication_required);
            if ($("dialog").open) $("dialog").close();
            $("dialog-fields").replaceChildren();
            text($("dialog-note"), "");
            render();
            $("code").focus();
        }
        throw Object.assign(new Error(result.error), {status: response.status});
    }
    return result;
}

function messageFor(error) {
    if (errors[error.message]) return errors[error.message];
    if (/^(oss_|rights_|hint_|limits_)/.test(error.message)) return ossText(error.message);
    if (error.name === "QuotaExceededError" || error.name === "SecurityError") {
        return "Browser storage is unavailable. Allow tab storage before sending a command.";
    }
    return error.status
        ? "The service refused the request. Check the latest state before trying again."
        : "The response was lost or the service is unavailable. Check the original request before retrying.";
}

function el(tag, value, className) {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    if (className) node.className = className;
    return node;
}

function text(node, value) {
    if (node.textContent !== value) node.textContent = value;
}

function patch(node, signature, build) {
    const next = JSON.stringify(signature);
    if (content.get(node) === next) return;
    node.replaceChildren(...build());
    content.set(node, next);
}

function setStatus(node, label, tone = "quiet") {
    text(node, label);
    node.dataset.tone = tone;
}

function icon(name) {
    const namespace = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(namespace, "svg");
    const use = document.createElementNS(namespace, "use");
    svg.setAttribute("aria-hidden", "true");
    use.setAttribute("href", "/assets/icons.svg#" + name);
    svg.append(use);
    return svg;
}

function rememberScope() {
    try {
        storage.setItem(scopeKey, JSON.stringify({factory: factoryId, session: selectedId, filter, view, detail: mobileDetail}));
    } catch {
        // Command admission checks storage independently.
    }
}

function project() {
    return projectList.find((item) => item.id === factoryId);
}

function session() {
    return project()?.sessions?.find((item) => item.session === selectedId);
}

function address(item) {
    const {session, generation, plan_version, turn} = item;
    return {session, generation, plan_version, turn};
}

function binding(item) {
    return key(item.installation, item.session) + "/" + item.generation + "/" + item.plan_version;
}

function taskOf(factory, id) {
    return factory.tasks.find((item) => item.task === id);
}

function details(item) {
    return sessionEvents.get(key(item.installation, item.session)) || [];
}

function verification(item) {
    return [...details(item)].reverse().find(({data}) => data.type === "factory_verification" &&
        data.generation === item.generation && data.plan_version === item.plan_version);
}

function decision(item, proof) {
    if (!proof?.data.data.packet_hash) return undefined;
    return [...details(item)].reverse().find(({data}) => data.type === "factory_review" &&
        data.generation === item.generation && data.plan_version === item.plan_version &&
        data.data.packet_hash === proof.data.data.packet_hash)?.data.data.decision;
}

function liveRoute(factory, item) {
    return details(item).findLast(({data}) => data.type === "turn_started" && data.turn === item.turn &&
        data.generation === item.generation)?.data.data;
}

function describe(factory, item) {
    const task = taskOf(factory, item.task);
    const proof = verification(item);
    const verdict = proof?.data.data.verdict;
    const savedDecision = decision(item, proof);
    const rows = details(item);
    const completed = rows.findLast(({data}) => data.type === "turn_finished" && data.generation === item.generation);
    const stale = !task || task.version !== item.plan_version || (proof && task.latest === "stale");
    if (item.turn && item.status === "active") {
        const working = rows.findLast(({data}) => data.turn === item.turn &&
            ["factory_reserved", "factory_receipt", "factory_verification", "text", "provider_action", "command"].includes(data.type));
        const kind = working?.data.type;
        const structured = factory.catalog.roles[item.role]?.requires.includes("structured_output");
        const action = ({
            factory_receipt: structured ? "Checking the candidate" : "Recording the receipt",
            factory_verification: "Recording the check result",
            factory_reserved: "Budget reserved for this handoff",
            text: "Receiving a reply",
            provider_action: "Executor reported an action",
        })[kind] || (kind === "command" ? structured ? "Waiting for a candidate" : "Waiting for a reply" : "Starting turn");
        return {group: "working", label: "Working", tone: "good", action};
    }
    if (item.revoked || item.status === "revoked") return {group: "finished", label: "Revoked", tone: "warn", action: "Session authority withdrawn"};
    if (item.status === "closed") return {group: "finished", label: "Closed", tone: "quiet", action: "Session closed"};
    if (stale) return {group: "finished", label: "Stale", tone: "warn", action: "Task changed. Prior work is historical."};
    if (verdict === "ready_for_review" && !savedDecision) {
        return {group: "decision", label: "Needs review", tone: "warn", action: "Candidate passed the product check"};
    }
    if (savedDecision) return {group: item.status === "idle" ? "ready" : "finished", label: savedDecision === "approved" ? "Approved" : "Rejected",
        tone: savedDecision === "approved" ? "good" : "warn", action: "Owner decision recorded"};
    if (item.status === "detached") {
        return {group: "finished", label: "Detached", tone: "warn", action: "Service restarted. Open a new session to continue."};
    }
    if (verdict && verdict !== "ready_for_review") return {group: "finished", label: verdict === "stale" ? "Stale" : "Check incomplete",
        tone: "warn", action: eventText(proof.data)};
    if (completed) return {group: "ready", label: "Your turn", tone: "quiet",
        action: completed.data.data.status === "completed" ? "" : eventText(completed.data)};
    return {group: "ready", label: "Ready", tone: "quiet", action: ""};
}

function turnLabel(status) {
    return ({
        completed: "Completed", interrupted: "Stopped", delivery_unknown: "Delivery unknown",
        failed: "Turn failed", discarded: "Discarded",
    })[status] || "Turn ended";
}

function eventText(event) {
    const data = event.data;
    switch (event.type) {
        case "session_opened": return "Session opened";
        case "session_closed": return "Session closed";
        case "session_revoked": return "Session authority withdrawn";
        case "task_changed": return "Session bound to a new task revision";
        case "turn_started": return "Turn started";
        case "factory_reserved": return "Reserved budget for this handoff";
        case "text": return "Agent text arrived";
        case "provider_action":
            return "Executor action · " + String(data.kind).replaceAll("_", " ") + " · " + String(data.state).replaceAll("_", " ");
        case "route_invalidated": return "Executor configuration changed. Wait for its terminal report.";
        case "answer": return "Final answer received";
        case "confirmed": return data.model ? "Executor confirmed " +
            routeName({model:data.model, reasoning:data.reasoning_advertised || data.reasoning}) : null;
        case "usage": return data.input_tokens != null && data.output_tokens != null ?
            "Usage observed · " + data.input_tokens + " input tokens · " + data.output_tokens + " output tokens" : "Usage unconfirmed";
        case "factory_receipt":
            return data.spent == null ? "Usage is unconfirmed. Check the receipt." :
                "Receipt recorded · " + data.spent + " " + data.spend_unit;
        case "factory_verification":
            return ({
                ready_for_review: "Product check passed",
                verification_failed: "Candidate failed the product check",
                stale: "Verification belongs to an earlier task",
                verification_not_run: "Product check did not run",
            })[data.verdict] || "Verification did not produce a reviewable result";
        case "factory_review": return data.decision === "approved" ? "Owner approved the checked result" : "Owner rejected the checked result";
        case "turn_finished": return turnLabel(data.status);
        case "command":
            return ({
                queued: "Command queued", dispatched: "Sending command", delivered: "Command delivered",
                accepted: "Executor accepted command", responded: "Executor returned a response",
                interrupted: "Executor confirmed stop", ineffective: "Stop had no effect",
                delivery_unknown: "Command delivery is unknown", rejected: "Executor rejected command",
                discarded: "Command discarded", failed: "Command failed",
            })[data.status] || "Command status updated";
        default: return null;
    }
}

function available(action, factory = project()) {
    const usable = factory?.kind === "node_migration" ? action.startsWith("node_") :
        factory?.kind === "oss_contributor" ? action.startsWith("oss_") : factory?.engine_available;
    return Boolean(synced && usable && !staleSnapshot(factory) &&
        !pending && !operations.marker && permissions.has(action));
}

function routeState(factory) {
    return routeStates.find((row) => row.id === factory?.id);
}

function roleName(role) {
    return ({conversation: "Conversation agent", author: "Author", reviewer: "Independent reviewer", generator: "Rule generator"})[role] || role;
}

async function refreshChoices() {
    const credential = token;
    const [routes, setup] = await Promise.allSettled([api("routes"), api("wizard")]);
    if (token !== credential) return;
    if (routes.status === "fulfilled") routeStates = routes.value.installations;
    if (setup.status === "fulfilled") wizardState = setup.value;
}

function approvedChoices(factory, role, blank, includeUnavailable = false) {
    const state = routeState(factory);
    return [["@inherit", blank], ...Object.entries(state?.roles[role] || {})
        .filter(([, value]) => includeUnavailable || value.available)
        .map(([id, value]) => [id, routeName(factory.catalog.routes[id]) + (value.available ? "" : " · Unavailable")])];
}

function factoryName(id) {
    const oss = wizardState?.ready?.installations.find(row=>row.id===id && row.adapter==="oss_contributor");
    if (oss || projectList.some(row=>row.id===id && row.kind==="oss_contributor")) {
        return "OSS · " + (oss?.registration || id.slice(-4));
    }
    if (projectList.some((item) => item.id === id && item.kind === "node_migration") ||
        wizardState?.ready?.installations.some((item) => item.id === id)) return "Node migration · " + id.slice(-4);
    const draft = wizardState?.drafts.find((row) => row.installation === id && row.stage === "active");
    if (draft) {
        const name = draft.adapter === "starter" ? "Routing starter" : "Amount review · " + draft.requirements.threshold;
        const others = wizardState.drafts.some((other) => other !== draft && other.stage === "active" &&
            other.adapter === draft.adapter && other.requirements.threshold === draft.requirements.threshold);
        return others ? name + " · " + id.slice(-4) : name;
    }
    if (id === "routes") return "Routing workspace";
    return id.replaceAll("-", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function openFactory(id) {
    if (!projectList.some((item) => item.id === id)) return;
    factoryId = id;
    selectedId = "";
    mobileDetail = false;
    mobileResult = null;
    view = "work";
    rememberScope();
    render();
    $(project()?.kind === "oss_contributor" ? "oss-heading" : project()?.kind === "node_migration" ? "node-heading" : "work-heading").focus();
}

function staleSnapshot(factory) {
    if (["node_migration","oss_contributor"].includes(factory.kind)) return Date.now() - snapshotAt > 5000;
    return Math.max(Date.now() - factory.sessions_observed_at, Date.now() - factory.tasks_observed_at,
        Date.now() - snapshotAt) > 5000;
}

function canOpen(factory, task, role) {
    const spec = factory.catalog.roles[role];
    if (!spec || !task) return false;
    const options = routeState(factory)?.effective[task.task];
    return (!options || Object.hasOwn(options.roles, role)) &&
        (!spec.requires.includes("structured_output") || task.admission === "allow");
}

function taskTitle(task) {
    if (!task) return "Unavailable task";
    if (task.criterion?.topic) return "Route " + task.criterion.topic + " requests";
    if (task.task === "classify") return "Classify amount";
    if (task.task === "check-rule") return "Independent amount review";
    if (task.task === "route-return") return "Route return requests";
    if (task.task === "route-control") return "Check route controls";
    return task.task.replaceAll("-", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function goalText(criterion, queue = criterion?.queue) {
    if (!queue) return "Select a supported queue to confirm the goal.";
    return "Route “" + criterion.topic + "” to “" + queue + "”. The product check also requires every other route and the default queue to stay the same.";
}

function selectSession(id, reveal = true) {
    if (drawer.open) drawer.close("session");
    if (selectedId !== id) {
        mobileResult = null;
        $("inspector").hidden = true;
        $("context-toggle").setAttribute("aria-expanded", "false");
    }
    selectedId = id;
    mobileDetail = reveal;
    notice = "";
    rememberScope();
    render();
    if (session()) void loadConversation(session());
    if (reveal && !$("session-panel").hidden) {
        $("detail").scrollTop = 0;
        $("session-heading").focus();
    }
}

function renderList(factory) {
    const list = $("list");
    const rows = (factory?.sessions || []).map((item) => ({
        id: item.session, role: item.role, task: item.task, name: taskTitle(taskOf(factory, item.task)),
        updated: details(item).at(-1)?.seq ?? 0, connection: factory.catalog.routes[item.route]?.connection || item.route,
        ...describe(factory, item)
    }));
    const titles = new Map();
    for (const row of rows) {
        const title = row.name + "/" + row.role;
        const matches = titles.get(title) || [];
        matches.push(row);
        titles.set(title, matches);
    }
    const visible = rows.filter((item) => filter === "all" || item.group === filter).sort((a, b) => b.updated - a.updated);
    for (const item of visible) {
        const peers = titles.get(item.name + "/" + item.role);
        if (peers.length > 1) {
            const same = peers.filter((peer) => peer.connection === item.connection && peer.id !== item.id);
            const label = item.connection ? "Via " + item.connection : "Connection unavailable";
            let length = 4;
            while (same.some((peer) => peer.id.startsWith(item.id.slice(0, length)))) length++;
            item.context = label + (same.length ? " · Session " + item.id.slice(0, length) : "");
        }
    }
    const activeRow = document.activeElement?.dataset.session;
    patch(list, visible.map(({updated, ...row}) => row), () => Object.entries(groups).flatMap(([group, label]) => {
        const members = visible.filter((row) => row.group === group);
        if (!members.length) return [];
        const section = el("section", undefined, "session-group");
        section.append(el("h2", label));
        for (const item of members) {
            const button = el("button", undefined, "session-row");
            button.type = "button";
            button.dataset.session = item.id;
            button.addEventListener("click", () => selectSession(item.id));
            const status = el("span", undefined, "status");
            setStatus(status, item.label, item.tone);
            const rowIcon = icon(item.role === "conversation" ? "message" : "agent");
            rowIcon.classList.add("row-icon");
            const meta = el("small");
            meta.append(el("span", item.role), status);
            if (item.context) meta.append(el("span", item.context));
            if (item.group === "working") meta.append(el("span", item.action));
            button.append(rowIcon, el("strong", item.name), meta);
            button.title = item.task + " · Session " + item.id.slice(0, 6);
            section.append(button);
        }
        return [section];
    }));
    for (const row of list.querySelectorAll("button[data-session]")) {
        if (row.dataset.session === selectedId) row.setAttribute("aria-current", "true");
        else row.removeAttribute("aria-current");
        if (activeRow === row.dataset.session && document.activeElement === document.body) row.focus({preventScroll: true});
    }
    $("list-empty").hidden = visible.length > 0;
    text($("list-empty"), !factory ? synced ? "No registered factories." : "Loading factory…" :
        factory.sessions.length ? "No sessions match this filter." :
        factory.control.paused ? "No open sessions." : "No sessions yet.");
}

function statusOf(factory, item) {
    const task = taskOf(factory, item.task);
    const isAuthor = factory.catalog.roles[item.role]?.requires.includes("structured_output");
    const active = item.status === "active" && Boolean(item.turn);
    const idle = item.status === "idle" && !item.turn;
    const live = liveRoute(factory, item);
    const current = Boolean(task && task.version === item.plan_version);
    let blocked = "";
    if (!synced || staleSnapshot(factory) || !factory.engine_available) blocked = "Wait for a fresh service snapshot.";
    else if (!permissions.has("submit")) blocked = "The owner policy does not allow sending turns.";
    else if (factory.control.paused) blocked = "Work is paused. To start, allow work in Settings.";
    else if (!current) blocked = "Bind this session to the current task revision to continue.";
    else if (isAuthor && task.admission !== "allow") blocked = item.role === "reviewer" ?
        "Wait for a verified author result for this amount." : task.task === "classify" ?
            "Set the amount to check in Settings." : "Confirm a supported goal in Settings.";
    else if (isAuthor && (task.remaining <= 0 || task.attempts >= task.attempt_limit)) blocked = "This task has reached its budget or attempt limit.";
    else if (!active && !idle) blocked = "Open a new session to continue.";
    else if (active && (isAuthor || !live?.configured?.includes("steer"))) blocked = "This route cannot accept another message during a turn. Wait for the turn to end.";
    else if (!active && factory.sessions.filter((row) => row.turn).length >= 4) blocked = "All four turn slots are in use. Wait for a turn to finish.";
    else if (isAuthor && factory.sessions.some((row) => row.task === item.task && row.turn)) blocked = "One turn per task is allowed. Wait for the active turn.";
    return {task, isAuthor, active, idle, live, current, blocked};
}

function modelChoice(factory, route, once = false) {
    const entry = factory.catalog.routes[route];
    if (!entry) return null;
    const {connection, model, reasoning, provider} = entry;
    return {route, once, connection, model, reasoning, provider};
}

function sameChoice(a, b) {
    if (!a || !b) return !a && !b;
    return Object.keys(b).every((name) => b[name] === a[name]);
}

function defaultDraftChoice(factory, item) {
    const steer = liveRoute(factory, item)?.configured.includes("steer");
    return modelChoice(factory, steer ? item.active_route || item.route : item.route);
}

function draftModelProblem(factory, item, draft) {
    if (draft?.confirmModel) return "The model change was not saved. Choose a model again before sending.";
    if (!draft?.choice) return draft?.text || draft?.earlierText ? "Confirm a model for this draft before sending." : "";
    const choice = draft.choice;
    const routes = routeState(factory);
    const matches = sameChoice(choice, modelChoice(factory, choice.route, choice.once));
    if (!matches || !routes || !routes.roles[item.role]?.[choice.route]?.available ||
        (choice.once ? !permissions.has("settings") ||
            choice.connection !== factory.catalog.routes[item.route]?.connection :
            choice.route !== defaultDraftChoice(factory, item)?.route)) {
        return "This draft’s saved model is unavailable or has changed. Choose a model before sending.";
    }
    if (choice.once && item.turn) return "This draft is for a new turn. Wait for the current turn to end.";
    return "";
}

function draftLocked(item) {
    return Boolean(operations.marker && (!activeCommand ||
        activeCommand.action === "submit" && activeCommand.binding === binding(item)));
}

function draftExecutorAvailable(factory, source, choice) {
    return Boolean(choice && routeState(factory)?.roles[source.role]?.[choice.route]?.available &&
        sameChoice(choice, modelChoice(factory, choice.route, choice.once)));
}

function draftDestinations(factory, source, draft) {
    const choice = draft?.choice;
    if (!draft?.text?.trim() || draft.dirty || draft.confirmModel ||
        !choice || source.plan_version !== taskOf(factory, source.task)?.version) return [];
    const keep = draftExecutorAvailable(factory, source, choice);
    if (!keep && !permissions.has("settings")) return [];
    return factory.sessions.filter(item => item.status === "idle" && !item.revoked && !item.turn &&
        item.generation === 1 && item.role === source.role && item.task === source.task &&
        item.plan_version === source.plan_version &&
        (keep ? item.route === choice.route : routeState(factory)?.roles[item.role]?.[item.route]?.available) &&
        !drafts.get(binding(item))?.revision && !details(item).some(event => event.data.type === "turn_started"));
}

function renderDetail(factory, item, sample) {
    $("detail-empty").hidden = Boolean(item);
    $("session-panel").hidden = !item;
    if (!item) return;
    const {task, isAuthor, active, idle, live, current, blocked} = statusOf(factory, item);
    const description = describe(factory, item);
    const pin = item.route;
    const draft = drafts.get(binding(item));
    const choice = draft?.choice;
    const draftProblem = draftModelProblem(factory, item, draft);
    const detachedDraft = item.status === "detached" && Boolean(draft?.text?.trim()) && !item.revoked;
    $("continue-draft-panel").hidden = !detachedDraft || !permissions.has("continue_draft");
    if (detachedDraft) {
        const candidates = draftDestinations(factory, item, draft);
        $("continue-draft").disabled = !available("continue_draft") || !candidates.length;
        const modelName = draft.choice ? routeName(draft.choice) : "Unconfirmed executor";
        let help = "Open a fresh session for the same task, role and executor. The original draft stays here.";
        if (draft.confirmModel || !draft.choice) help = "This draft’s executor was not confirmed. The original draft stays here.";
        else if (!current) help = "The task revision changed. The original draft stays here.";
        else if (!draftExecutorAvailable(factory, item, draft.choice)) help = "The saved executor is unavailable. " +
            (candidates.length ? "Choose an available session and model. The copy will stay unsent." :
                permissions.has("settings") ? "Open an available session for the same task and role to copy this draft." : "The original draft stays here.");
        else if (candidates.length) help = "Choose a fresh session for this draft. You can review it there before sending.";
        text($("continue-draft-help"), modelName + ". " + help);
    }
    const next = choice?.route || pin;
    const model = live || choice || factory.catalog.routes[next];
    const lastStart = details(item).findLast(({data}) => data.type === "turn_started")?.data;
    setStatus($("session-status"), description.label, description.tone);
    text($("session-label"), roleName(item.role));
    $("session-workspace").hidden = !sample;
    if (sample) text($("session-workspace"), factoryName(factory.id));
    text($("recipient"), isAuthor ? "" : "Private session");
    $("role-icon").setAttribute("href", "/assets/icons.svg#" + (isAuthor ? "agent" : "message"));
    const title = taskTitle(task);
    text($("session-heading"), title);
    text($("session-full-title"), title);
    $("session-full-title").hidden = !sample;
    text($("session-action"), description.group === "decision" || description.action === description.label ||
        decision(item, verification(item)) ? "" : description.action);
    const confirmed = active && details(item).findLast(({data}) => data.type === "confirmed" &&
        data.turn === item.turn && data.data.model === live?.model);
    const routeLabel = model ? routeName(model) + (live ? confirmed ? " · Confirmed for this turn" : " · Selected for this turn" :
        " · Next turn") : "No approved model";
    const routeDetail = (id, value) => value ? routeName(value) + " · " + id + " via " + value.connection :
        id ? id + " · Details unavailable" : "No route recorded";
    const pinned = factory.catalog.routes[pin];
    const pinReference = pinned ? pin + " via " + pinned.connection : routeDetail(pin, pinned);
    const unavailable = routeState(factory)?.roles[item.role]?.[next]?.available === false;
    text($("pinned-route"), routeDetail(pin, pinned));
    text($("next-route"), idle ? (next === pin ? "Session pin · " + pinReference :
        "One-turn request · " + routeDetail(next, choice || factory.catalog.routes[next])) +
        (unavailable ? " · Unavailable" : draftProblem ? " · Confirm model" : "") :
        active ? "Session pin for a later turn · " + pinReference : "No turn available");
    text($("compose-model"), routeLabel);
    text($("turn-model-name"), !live && draftProblem && (!choice || draft.confirmModel) ? "Confirm draft model" :
        model?.model.length > 36 ? model.model +
        (model.reasoning ? " · " + model.reasoning + " reasoning" : "") : routeName(model));
    text($("turn-model-state"), live ? confirmed ? " · Confirmed for this turn" : " · Selected for this turn" :
        draftProblem && (!choice || draft.confirmModel) ? "" : next !== pin ? " · Selected next" : " · Next turn");
    $("turn-model-state").classList.toggle("model-inherited", !live && next === pin);
    $("turn-model").hidden = !model && !draftProblem;
    $("turn-model").disabled = !idle || !routeState(factory) || draftLocked(item) || !threads.has(binding(item)) ||
        (!permissions.has("settings") && !draftProblem);
    if (!active && idle && !routeState(factory)?.roles[item.role]?.[next]?.available && routeState(factory)) {
        text($("compose-model"), "Selected route unavailable. Choose another model or restore access in Settings.");
        text($("turn-model-state"), " · Unavailable");
        $("turn-model-state").classList.remove("model-inherited");
    }
    const applied = lastStart?.data;
    const usedPin = applied && pinned && applied.route === pin && applied.model === pinned.model &&
        applied.reasoning === pinned.reasoning && applied.connection === pinned.connection;
    text($("applied-route"), lastStart ? (usedPin ? "Pinned route · " + pinReference : routeDetail(applied.route, applied)) +
        (lastStart.turn === item.turn ? " · Current turn" : lastStart.generation === item.generation ? " · Last turn" : " · Earlier binding") :
        "No turn has started");
    const observed = lastStart && details(item).findLast(({data}) => data.type === "confirmed" &&
        data.turn === lastStart.turn && data.generation === lastStart.generation && data.data.model)?.data.data;
    text($("bound-model"), observed ? routeName({
        model: observed.model, reasoning: observed.reasoning_advertised || observed.reasoning,
    }) + (observed.model === lastStart.data.model ? " confirmed" : " reported by the provider") :
        lastStart ? "Provider has not confirmed this selection" : "No provider observation");
    text($("budget"), task ? task.spent + " spent · " + task.reserved + " reserved · " + task.remaining + " of " +
        task.limit + " " + task.unit + " left · " + task.attempts + "/" + task.attempt_limit + " attempts" +
        (task.below_threshold ? " · Budget warning" : "") : "No current budget");
    text($("revision"), launchScope && model?.model === "starter-demo" ? (current ? "Current goal" : "Earlier goal") :
        item.task + " · Revision " + item.plan_version.slice(0, 10) + " · Binding " + item.generation + (current ? "" : " · Stale"));
    text($("goal"), task?.criterion ? (current ? "" : "Current goal · ") + goalText(task.criterion) : "The registered adapter owns this task’s criterion.");

    const routeCanStop = active && live?.configured?.includes("interrupt");
    const canStop = routeCanStop && permissions.has("interrupt");
    const stopId = active && stopRequests.get(item.turn);
    const stopStatus = stopId && details(item).findLast(({data}) => data.type === "command" &&
        data.data.id === stopId)?.data.data.status;
    const stopping = stopId && (!stopStatus || ["accepted", "delivered", "queued", "dispatched"].includes(stopStatus));
    $("stop").hidden = !canStop;
    $("stop").disabled = !available("interrupt") || !canStop || stopping;
    text($("stop"), stopping ? "Stop requested" : "Stop turn");
    $("route").disabled = !available("route") || !idle;
    $("edit").disabled = !available("edit") || !task?.editable;
    $("close-session").disabled = !available("close") || !idle;
    $("revoke").disabled = !available("revoke") || (!idle && !active);
    $("revoke").hidden = !permissions.has("revoke");
    $("rebind").hidden = !idle || current;
    $("rebind").disabled = $("route").disabled;
    let controlCopy = "Open a new session for live work.";
    if (active) {
        if (stopping) controlCopy = "Stop requested. Waiting for the executor’s terminal report.";
        else if (canStop) controlCopy = "";
        else if (!live) controlCopy = "Waiting for this turn’s route and controls.";
        else if (routeCanStop) controlCopy = "The owner policy does not allow stop requests on this service.";
        else controlCopy = "This route can’t stop mid-turn. Wait for its result.";
    } else if (idle) {
        controlCopy = current ? "" : "Bind the current goal before continuing.";
    }
    text($("control-limit"), controlCopy);

    const draftKey = binding(item);
    if (composeKey !== draftKey) {
        composeKey = draftKey;
        followLatest = true;
        historySize = 24;
        historyStart = null;
        $("message").value = drafts.get(draftKey)?.text || "";
    }
    const hintSupported = isAuthor && task?.editable;
    $("message").hidden = Boolean(isAuthor && !hintSupported);
    $("message").disabled = Boolean(isAuthor && !hintSupported) || (!idle && !active);
    $("message").readOnly = draftLocked(item);
    $("restore-draft").hidden = !draft?.earlierText || !$("message").checkVisibility();
    $("restore-draft").disabled = draftLocked(item);
    $("message-label").hidden = $("message").hidden;
    $("message").required = !isAuthor;
    const messageLabel = isAuthor ? "Advice for this handoff (optional)" : "Message the " + roleName(item.role).toLowerCase();
    text($("message-label"), messageLabel);
    $("message").placeholder = sample ? messageLabel : "";
    text($("send-label"), isAuthor ? item.role === "reviewer" ? "Run independent check" : "Run check" : active ? "Steer turn" : "Send message");
    $("send").toggleAttribute("data-icon-only", !isAuthor && !active);
    const threadFailed = threadErrors.has(draftKey);
    const routeBlocked = idle && routeState(factory) && !routeState(factory).roles[item.role]?.[next]?.available;
    $("send").disabled = Boolean(blocked || routeBlocked || draftProblem) || !available("submit") || !threads.has(draftKey) || threadFailed;
    $("history-problem").hidden = !threadFailed;
    text($("history-notice"), threadFailed ? "Conversation history is partial. The saved draft is unconfirmed. Sending is paused until history reloads." : "");
    $("history-retry").disabled = loadingThreads.has(draftKey);
    $("result-switch").hidden = !verification(item);
    const resultShown = mobileResult ?? Boolean(verification(item) && document.activeElement !== $("message"));
    $("session-panel").dataset.mobileView = resultShown ? "result" : "conversation";
    $("result-evidence").setAttribute("aria-pressed", resultShown);
    $("result-conversation").setAttribute("aria-pressed", !resultShown);

    text($("compose-help"), (threadFailed ? "Retry history before sending." : "") || blocked || draftProblem ||
        (routeBlocked ? "Select an available model before sending." : "") || (hintSupported ? "Advice is for this handoff. Edit the goal to change what gets checked." :
        isAuthor ? "This adapter accepts its registered task input." :
            active ? "This message goes to the active turn." : ""));
    text($("draft-state"), draft?.earlierText ? "An earlier draft is available for this session." :
        draft?.confirmModel && !draft.dirty ? "Saved text restored" :
        draft?.dirty ? (draft.failed ? "Draft not saved. Keep this tab open." : "Saving draft…") :
        draft?.text || draft?.choice?.once ? "Draft saved privately" : "");
    renderMessages(item, isAuthor);
    renderActivity(item, !current || task?.latest === "stale");
    if (followLatest) $("thread").scrollTop = $("thread").scrollHeight;
    renderProof(factory, item, {idle, current, task});
    updateMessageShortcut();
}

function conversationBinding(item) {
    return {installation: item.installation, session: item.session, generation: item.generation,
        plan_version: item.plan_version};
}

function updateDraft(item, value, choice, selectingModel = false) {
    draftRevision = Math.max(draftRevision + 1, Date.now() * 1000);
    const id = binding(item);
    const marker = pendingDraftModel(id);
    const previous = drafts.get(id);
    const draft = {text: value, choice, revision: draftRevision, dirty: true,
        confirmModel: !selectingModel && previous?.confirmModel};
    if (selectingModel || (!draft.confirmModel && storage.getItem(marker))) {
        // Store the revision before dispatch. The draft and model stay on the host.
        storage.setItem(marker, String(draft.revision));
    }
    drafts.set(id, draft);
    void saveDraft(item, draft);
    return draft;
}

function saveDraft(item, draft) {
    if (!token) return Promise.resolve(false);
    if (draft.saving) return draft.saving;
    const id = binding(item);
    const credential = token;
    draft.saving = (async () => {
        try {
            const saved = await api("console/draft", {...conversationBinding(item), revision: draft.revision,
                text: draft.text, choice: draft.choice});
            draftRevision = Math.max(draftRevision, saved.revision);
            const matched = saved.revision === draft.revision && saved.text === draft.text &&
                sameChoice(saved.choice, draft.choice);
            draft.dirty = draft.failed = !matched;
            const marker = pendingDraftModel(id);
            if (token === credential && matched && storage.getItem(marker) === String(draft.revision)) {
                storage.removeItem(marker);
            }
            return matched;
        } catch {
            draft.failed = true;
            return false;
        } finally {
            draft.saving = null;
            if (session() && binding(session()) === id) render();
        }
    })();
    return draft.saving;
}

const loadingThreads = new Set();
async function loadConversation(item, returnFocus = false) {
    const id = binding(item);
    if (!token || loadingThreads.has(id)) return;
    const credential = token;
    loadingThreads.add(id);
    try {
        const snapshot = await api("console/thread", conversationBinding(item));
        if (token !== credential) return;
        threadErrors.delete(id);
        threads.set(id, snapshot.messages);
        const local = drafts.get(id);
        const saved = snapshot.draft || {revision: 0, text: "", choice: null, earlierText: snapshot.earlier_draft};
        const marker = pendingDraftModel(id);
        const expected = storage.getItem(marker);
        draftRevision = Math.max(draftRevision, saved.revision, Number(expected));
        if (expected && String(saved.revision) === expected && saved.choice && !local?.dirty) {
            storage.removeItem(marker); // The write reached the host even if its response was lost.
        }
        if (storage.getItem(marker)) saved.confirmModel = true;
        if (!local || !local.dirty && (saved.revision > local.revision ||
                saved.revision === local.revision && (!local.consumed || !saved.text && !saved.choice))) {
            drafts.set(id, saved);
            if (composeKey === id && $("message").value !== saved.text) $("message").value = saved.text;
        }
        if (local?.dirty && !local.saving) void saveDraft(item, local);
    } catch {
        if (token === credential) threadErrors.add(id);
    } finally {
        loadingThreads.delete(id);
        render();
        if (returnFocus && view === "work" && session() && binding(session()) === id &&
            [$("history-retry"), document.body].includes(document.activeElement)) {
            if (threadErrors.has(id)) $("history-retry").focus();
            else ($("message").disabled ? $("thread") : $("message")).focus();
        }
    }
}

function renderMessages(item, isAuthor) {
    const rows = details(item);
    const replies = new Map();
    const deliveries = new Map();
    const saved = threads.get(binding(item)) || [];
    const messages = new Map(saved.map((message) => [message.id, message]));
    const lines = [];
    const includeOwner = (message, seq = null) => {
        const line = {...message, key: message.id, owner: true, seq, order: message.time, label: isAuthor ? "Owner advice" : "Your message",
            delivery: message.status === "failed" ? "Not delivered" : "Delivery unconfirmed"};
        deliveries.set(message.id, line);
        lines.push(line);
        return line;
    };
    for (const {data, observed_at, seq} of rows) {
        if (data.type === "command" && messages.has(data.data.id)) {
            const line = deliveries.get(data.data.id) || includeOwner(messages.get(data.data.id), seq);
            line.delivery = data.data.status === "responded" ? "" : eventText(data);
        }
        if (["text", "answer"].includes(data.type) && typeof data.data.text === "string") {
            let reply = replies.get(data.turn);
            if (!reply) {
                reply = {key: data.turn, label: "Agent reply", generation: data.generation, seq,
                    value: "", time: observed_at, order: observed_at, provisional: true};
                replies.set(data.turn, reply);
                lines.push(reply);
            }
            if (data.type === "answer") {
                reply.provisional = false;
                reply.value = data.data.text;
                reply.time = observed_at;
            } else {
                reply.value += data.data.text;
            }
        }
    }
    for (const message of saved) {
        if (!deliveries.has(message.id)) includeOwner(message);
    }
    lines.sort((a, b) => a.order - b.order || (a.seq ?? 0) - (b.seq ?? 0));
    const messagesNode = $("messages");
    const viewport = $("thread");
    const top = viewport.getBoundingClientRect().top;
    const anchor = !followLatest && [...messagesNode.children].find((row) => row.getBoundingClientRect().bottom > top);
    const offset = anchor ? anchor.getBoundingClientRect().top - top : 0;
    const count = Math.max(0, lines.length - historySize);
    const previous = lines.findIndex((line) => line.key === historyStart);
    const start = !followLatest && previous >= 0 ? previous : count;
    const visible = lines.slice(start);
    historyStart = visible[0]?.key ?? null;
    const earlier = $("earlier");
    if (!start && document.activeElement === earlier) viewport.focus({preventScroll: true});
    earlier.hidden = !start;
    text(earlier, "Show earlier messages (" + start + ")");
    patch(messagesNode, [item.generation, visible], () => visible.map((line, index) => {
        const row = el("li");
        row.dataset.line = line.key;
        if (line.owner) row.dataset.owner = "";
        const byline = el("div", undefined, "message-byline");
        const recurring = visible.slice(0, index).some((previous) => Boolean(previous.owner) === Boolean(line.owner));
        byline.append(el("span", line.label, recurring ? "sr-only" : "speaker"));
        const status = [ line.provisional ? "Draft reply" : line.delivery,
            line.generation !== item.generation ? "Earlier task" : ""].filter(Boolean).join(" · ");
        if (status) {
            byline.dataset.status = "";
            if (!recurring) {
                const separator = el("span", " · ", "byline-separator");
                separator.setAttribute("aria-hidden", "true");
                byline.append(separator);
            }
            byline.append(el("span", status));
        }
        else if (recurring) byline.classList.add("sr-only");
        const stamp = el("time");
        stamp.dateTime = new Date(line.time).toISOString();
        stamp.className = "sr-only";
        text(stamp, time.format(line.time));
        byline.append(stamp);
        row.append(byline, el("p", line.value));
        return row;
    }));
    if (anchor) {
        const restored = [...messagesNode.children].find((row) => row.dataset.line === anchor.dataset.line);
        if (restored) viewport.scrollTop += restored.getBoundingClientRect().top - top - offset;
    }
    text($("message-status"), threadErrors.has(binding(item)) ? "Only available activity is shown." :
        visible.length ? "" : threads.has(binding(item)) ? "No messages on this task yet." : "Loading conversation…");
    const final = replies.size && [...replies.values()].findLast((line) => !line.provisional);
    text($("reply-status"), final ? "Agent reply at " + time.format(final.time) : "");
}

function renderActivity(item, stale) {
    const recent = details(item).filter(({data}) => eventText(data)).slice(-24).reverse();
    const history = (event) => event.generation !== item.generation || (stale &&
        ["factory_verification", "factory_review"].includes(event.type));
    const summary = (event) => eventText(event) + (history(event) ? " · Earlier task binding" : "");
    const newest = recent.find(({data}) => !["command", "text", "turn_started"].includes(data.type));
    text($("activity-latest"), newest ? time.format(newest.observed_at) + " · " + summary(newest.data) : "No activity yet");
    const markers = recent.filter(({data}) => data.generation === item.generation &&
        (["factory_reserved", "factory_verification", "factory_review", "provider_action"].includes(data.type) ||
            data.type === "turn_finished" && data.data.status !== "completed"))
        .slice(0, 3).reverse();
    patch($("milestones"), [stale, markers.map((row) => row.seq)], () => markers.map(({data, observed_at}) => {
        const row = el("li");
        if (history(data)) row.dataset.historical = "";
        const stamp = el("time", time.format(observed_at));
        stamp.dateTime = new Date(observed_at).toISOString();
        row.append(icon(history(data) ? "work" : "check"), el("span", summary(data)), stamp);
        return row;
    }));
    patch($("events"), [stale, item.generation, recent.map((row) => row.seq)], () => {
        if (!recent.length) return [el("li", "No activity observed yet.", "muted")];
        return recent.map(({data, observed_at}) => {
            const row = el("li");
            const stamp = el("time", time.format(observed_at));
            stamp.dateTime = new Date(observed_at).toISOString();
            stamp.title = new Date(observed_at).toLocaleString();
            row.append(stamp, el("span", summary(data)));
            return row;
        });
    });
}

function reviewDestination(factory, task, packet) {
    const gate = task?.independent_review;
    if (gate?.packet !== packet || !gate?.target) return {};
    const target = gate.target;
    const eligible = factory.sessions.find((item) => item.task === target.task &&
        item.plan_version === target.version && item.role === target.role && !item.revoked &&
        ["idle", "active"].includes(item.status));
    const currentTask = taskOf(factory, target.task);
    const route = routeState(factory)?.effective[target.task];
    const mayOpen = currentTask?.version === target.version && route?.version === target.version &&
        currentTask.admission === "allow" && route.roles[target.role]?.available;
    return {target, eligible, mayOpen};
}

function renderProof(factory, item, {idle, current, task}) {
    const proof = verification(item);
    const packet = proof?.data.data.packet_hash;
    const review = decision(item, proof);
    const result = packet ? inspected.get(binding(item) + "/" + packet) : null;
    const recorded = review || result?.decision;
    const historical = !current || task?.latest === "stale" || proof?.data.data.verdict === "stale";
    $("proof").hidden = !proof;
    if (!proof) {
        $("send").classList.add("primary");
        return;
    }
    const passed = proof.data.data.verdict === "ready_for_review";
    const canInspect = Boolean(passed && packet && !historical && factory.review && (idle || item.status === "detached") && !item.turn);
    $("proof").dataset.verdict = historical ? "earlier" : passed ? "passed" : "incomplete";
    $("proof").querySelector("use").setAttribute("href", "/assets/icons.svg#" + (historical ? "history" : passed ? "check" : "warning"));
    text($("proof-title"), historical ? "Earlier verification" : passed && recorded ?
        (recorded === "approved" ? "Result approved" : "Result rejected") : eventText(proof.data));
    text($("proof-summary"), historical ? "The goal changed. Run a new check for the current task." :
        !passed ? "This attempt cannot be approved. See the session activity for its outcome." :
        recorded ? "The owner’s decision is recorded. The candidate can be inspected here." :
            result ? "Review the observed change before recording your decision." :
                packet ? "Inspect the observed change to review this candidate." : "");
    $("inspect").hidden = !passed || !packet || Boolean(result) || historical;
    $("inspect").disabled = !canInspect || !available("inspect");
    $("send").classList.toggle("primary", !canInspect || Boolean(recorded));
    const ownerDecision = passed && canInspect && !recorded && permissions.has("review");
    const gate = task?.independent_review;
    const blocked = Boolean(gate && (gate.packet !== packet || !gate.ready));
    $("inspect").classList.toggle("primary", canInspect && !recorded && !blocked);
    const {eligible, mayOpen} = ownerDecision && blocked ? reviewDestination(factory, task, packet) : {};
    $("review-next").hidden = !ownerDecision || !blocked;
    text($("review-next-copy"), eligible ? "Open the reviewer session for this result. Reviewing takes a separate turn." :
        mayOpen ? "An independent check is required for this result. Opening a session does not start a turn." :
            "An independent check is required for this result. Wait for the reviewer route or check its access in Settings.");
    text($("reviewer-session"), eligible ? "Go to reviewer session" : "Open reviewer session");
    $("reviewer-session").hidden = !eligible && !mayOpen;
    $("reviewer-session").disabled = !eligible && (!available("open") || factory.control.paused);
    $("approve").hidden = !ownerDecision || !result || blocked;
    $("reject").hidden = !ownerDecision || !result;
    $("approve").disabled = $("reject").disabled = !available("review");
    patch($("proof-evidence"), [packet, historical, result], () => {
        if (historical || !result) return [];
        const observed = result.evidence?.evidence;
        const section = el("div");
        if (observed?.batch) {
            section.append(el("p", "Amount " + observed.batch.amount + " · Result: " + observed.observed));
            section.append(el("p", observed.author_packet ? "Independent review matched the author’s exact result." :
                "The verified classification matched the rule."));
        }
        if (observed && typeof observed === "object" && "after" in observed) {
            const topic = el("p", "Topic · " + observed.topic);
            const route = el("div", undefined, "evidence-route");
            const before = el("p", undefined, "evidence-queue");
            before.append(el("span", "Before"), el("strong", observed.before));
            const after = el("p", undefined, "evidence-queue");
            after.dataset.result = "";
            after.append(el("span", "After"), el("strong", observed.after));
            route.append(before, icon("route-switch"), after);
            section.append(topic, route);
            section.append(el("p", observed.other_routes_preserved ? "Other routes preserved. Candidate only." : "Other routes changed."));
        }
        const technical = el("details", undefined, "disclosure evidence-detail");
        technical.append(el("summary", "Check details"));
        if (observed?.control && typeof observed.control === "object") {
            technical.append(el("p", "Default: " + observed.control.fallback + " · Unknown topic: " + observed.control.unknown_queue));
        } else if (typeof observed?.control === "string") {
            technical.append(el("p", "Control route: " + observed.control));
        }
        if (result.proposal && typeof result.proposal === "object") {
            technical.append(el("p", "Checked table · " + Object.entries(result.proposal)
                .map(([topic, queue]) => topic + ": " + String(queue)).join(" · ")));
        }
        if (result.artifact_hash) technical.append(el("p", "Artifact " + result.artifact_hash, "digest"));
        technical.append(el("p", "Packet " + packet, "digest"));
        section.append(technical);
        return [section];
    });

}

function renderSettings(factory) {
    if (!factory) return;
    text($("settings-admission"), factory.control.paused
        ? "Work is paused. An existing turn can still finish."
        : "Eligible agents can start work.");
    const toggle = factory.control.paused ? "resume" : "pause";
    text($("admissions-toggle"), actions[toggle]);
    $("admissions-toggle").disabled = !available(toggle);
    $("quota").querySelector("button").disabled = !available("settings");
    $("route-preferences").disabled = !available("settings") || !routeState(factory);
    $("route-access").disabled = $("route-preferences").disabled;
    $("rule-input").hidden = !taskOf(factory, "classify");
    $("rule-input").disabled = !available("input") || factory.control.paused;
    if (modelKey !== factory.id) {
        modelKey = factory.id;
        $("quota-value").value = factory.control.quota_threshold;
    }
    const routes = Object.entries(factory.catalog.routes);
    patch($("models"), [routes, factory.catalog.roles, factory.inventory], () => {
        if (!routes.length) return [el("p", "No approved routes are registered.", "muted")];
        return routes.map(([id, route]) => {
            const row = el("div");
            const roles = Object.entries(factory.catalog.roles).filter(([, role]) => role.default === id).map(([name]) => name);
            const size = factory.inventory?.[route.connection]?.[route.model];
            row.append(el("strong", route.model), el("p", id + " · " + route.provider +
                (route.reasoning ? " · " + route.reasoning + " reasoning" : "") +
                (Number.isFinite(size) ? " · " + size.toLocaleString() + " bytes" : ""), "fine muted"));
            if (roles.length) row.append(el("p", "Default for " + roles.join(", "), "fine muted"));
            return row;
        });
    });
    const allowEdit = available("edit");
    patch($("tasks"), [factory.id, factory.tasks, allowEdit], () => factory.tasks.map((task) => {
        const row = el("div");
        row.append(el("strong", taskTitle(task)), el("p", task.task + " · " +
            (task.admission === "allow" ? "Eligible" : "Admission blocked"), "fine muted"));
        if (task.criterion) row.append(el("p", goalText(task.criterion), "fine"));
        if (task.editable) {
            const button = el("button", "Edit goal");
            button.type = "button";
            button.disabled = !allowEdit;
            button.addEventListener("click", () => editTask(task.task));
            row.append(button);
        }
        return row;
    }));
}

function renderRecovery() {
    const result = operations.result;
    $("recovery").hidden = !operations.marker || Boolean(activeCommand && !activeCommand.recovering &&
        (!result || result.status === "accepted"));
    if ($("recovery").hidden) return;
    const done = terminal.has(result?.status);
    const elapsed = Date.now() >= operations.marker.expires_at;
    const node = result?.action?.startsWith("oss_") || result?.action?.startsWith("node_") || result?.action === "wizard_install_ready" ||
        projectList.some((item) => item.id === operations.marker.installation && item.kind === "node_migration");
    const copy = ({
        accepted: "The service admitted this command. Waiting for its result.",
        succeeded: node ? "The service confirmed this request. Check the exercise for its current status and receipts." :
            "The service confirmed this command. Check the session for turn delivery or completion.",
        failed: errors[result?.error] || (node ? "The request failed. Read the exercise status before trying again." :
            "The command failed. Check the session and task state before trying again."),
        outcome_unknown: node ? "The outcome is unknown after an interruption. Check the exercise and original receipts before requesting more work." :
            "The outcome is unknown after an interruption. Check the original turn and its receipt before starting more work.",
        not_admitted: "The request was closed without admission. You can send a new command after acknowledging it.",
    })[result?.status] || (elapsed
        ? "The original request window ended. Check its status or close it if the service never received it."
        : "Admission is unconfirmed. Check its status or retry the original request from this page.");
    text($("tracked"), (lookupUnconfirmed ? "Command status is temporarily unavailable. " : "") + copy);
    $("check").disabled = !token || pending || done;
    $("retry").disabled = !token || pending || done || !operations.envelope || elapsed;
    $("close-expired").disabled = !token || pending || Boolean(result) || !elapsed;
    $("acknowledge").disabled = pending || !done;
}

function renderRecentSessions(factory) {
    const rows = token && factory ? recentSessions.filter(row => row.installation === factory.id && row.status !== "succeeded") : [];
    $("owner-recovery").hidden = !rows.length || view !== "work";
    patch($("owner-recovery-list"), rows, () => rows.map(row => {
        const title = row.action === "open" ? "Open session" : "Copy draft";
        const labels = {accepted: "Accepted", succeeded: "Completed", failed: "Failed", outcome_unknown: "Outcome unknown"};
        const detail = row.status === "outcome_unknown" ?
            (row.action === "open" ? "The host stopped before confirming a session. Check Sessions for the result. Opening a session does not run a turn." :
                "The host stopped before confirming the copy. Check the destination before requesting another copy.") : "";
        const entry = el("li");
        entry.append(el("strong", title), el("span", labels[row.status] || "Status unavailable", "status"));
        if (detail) entry.append(el("p", detail));
        return entry;
    }));
}

function placeSessionChrome(paired, sample) {
    const bar = $("app-bar");
    const brand = $("brand");
    const nav = $("navigation");
    const environment = $("environment");
    const brandHome = paired ? $("roster-brand") : bar;
    const navHome = paired ? $("roster-navigation") : bar;
    const environmentHome = sample ? $("session-environment") :
        paired && !drawerBreakpoint.matches ? $("roster-environment") : bar;
    if (brand.parentElement !== brandHome) brandHome.prepend(brand);
    if (nav.parentElement !== navHome) navHome.append(nav);
    if (environment.parentElement !== environmentHome) environmentHome.append(environment);
}

function render() {
    const factory = project();
    const item = session();
    const isNode = factory?.kind === "node_migration";
    const isOSS = factory?.kind === "oss_contributor";
    const readyWork = isNode || isOSS;
    const sample = Boolean(token && view === "work" && item && !readyWork);
    document.body.toggleAttribute("data-session-sample", sample);
    document.body.toggleAttribute("data-workspace-shell", Boolean(token));
    $("workspace").dataset.sessions = String(view === "work" && !readyWork);
    $("roster").dataset.sessions = $("workspace").dataset.sessions;
    $("show-sessions").hidden = !sample;
    $("surface-menu").hidden = !token || sample;
    if (!token && drawer.open) drawer.close();
    placeSessionChrome(Boolean(token), sample);
    const fresh = Boolean(factory && synced && !staleSnapshot(factory) && (readyWork || factory.engine_available));
    const connectionLabel = token && factory && !fresh && synced ?
        ((readyWork || factory.engine_available) ? "Snapshot stale" : "Engine unavailable") : connection;
    $("connection").dataset.tone = fresh ? "good" : pairedBefore ? "warn" : "quiet";
    text($("connection-label"), connectionLabel);
    text($("connection-short"), ({"Local service online": "Online", "Service unavailable": "Offline",
        "Engine unavailable": "Engine down", "Recovering event history…": "Syncing…"})[connectionLabel] || connectionLabel);
    text($("notice"), notice);
    $("notice").hidden = !notice || !token;
    $("login").hidden = Boolean(token);
    $("workspace").hidden = !token;
    $("navigation").hidden = !token;
    $("back").hidden = !token || view !== "work" || !mobileDetail || !item;
    $("sessions-switch").hidden = $("back").hidden;
    renderRecovery();
    renderRecentSessions(factory);
    const model = item && (liveRoute(factory, item) || factory.catalog.routes[item.route]);
    const routes = Object.values(factory?.catalog?.routes || {});
    demoBadge.hidden = document.body.dataset.demo !== "true" || !(readyWork ||
        (item ? model?.provider === "demo" : routes.length && routes.every(route => route.provider === "demo")));
    const nextDemoScope = JSON.stringify([view, factory?.id, item?.session, item?.task, item?.plan_version]);
    if (demoScope !== nextDemoScope || demoBadge.hidden) demoBadge.open = false;
    demoScope = nextDemoScope;
    if (!token) return;
    for (const id of ["installation", "settings-installation", "node-installation", "oss-installation"]) {
        const select = $(id);
        const names = projectList.map(({id: factory}) => [factory, factoryName(factory)]);
        patch(select, names, () => names.map(([id,name]) => new Option(name,id)));
        if (select.value !== factoryId) select.value = factoryId;
        select.disabled = !projectList.length;
    }
    $("filter").value = filter;
    $("workspace").dataset.detail = String(view === "work" && mobileDetail && Boolean(item));
    $("settings").hidden = view !== "settings";
    for (const section of $("settings").querySelectorAll("[data-session-settings]")) section.hidden = readyWork;
    $("detail").hidden = $("filter-scope").hidden = view !== "work" || readyWork;
    $("node-work").hidden = view !== "work" || !isNode;
    $("oss-work").hidden = view !== "work" || !isOSS;
    if ($("oss-work").hidden) ossWork?.depart();
    $("wizard").hidden = view !== "wizard";
    $("wizard-nav").setAttribute("aria-current", view === "wizard" ? "page" : "false");
    $("work-nav").setAttribute("aria-current", view === "work" ? "page" : "false");
    $("settings-nav").setAttribute("aria-current", view === "settings" ? "page" : "false");
    setStatus($("admission"), factory ? (factory.control.paused ? "Work paused" : "Work allowed") : "No factory selected",
        factory ? factory.control.paused ? "warn" : "good" : "quiet");
    text($("release"), factory && !readyWork ? "Factory " + factory.release.release.version + " · Loopback" : "Loopback");
    const canOpenSession = available("open") && !factory.control.paused && factory.tasks.length &&
        Object.keys(factory.catalog.roles).length;
    $("new").disabled = !canOpenSession;
    $("new").hidden = !factory || factory.control.paused;
    const paused = factory?.control.paused;
    const empty = Boolean(factory && !readyWork && !factory.sessions.length);
    text($("empty-heading"), !factory ? "Getting your factory" : empty ? "Start your first session" : "Select a session");
    text($("empty-copy"), !factory ? (synced ? "Ask the owner to check the local service configuration." : "Waiting for the local service.") :
        empty ? (paused ? "Allow work, then choose a role and task. Opening a session does not start a run." :
            "Choose an agent role and a task. The session will stay here while it works.") :
            "Choose a session to see the agent’s task, messages and results.");
    for (const id of ["empty-action", "mobile-start"]) {
        $(id).hidden = !empty || (id === "mobile-start" ? !paused : !paused && !canOpenSession);
        text($(id), paused ? "Open work settings" : "Open session");
    }
    renderList(readyWork ? null : factory);
    renderDetail(factory, item, sample);
    if (view === "settings" && !readyWork) renderSettings(factory);
    if (view === "work" && isOSS) {
        const ready = wizardState?.ready;
        const attached = ready?.installations.find(row => row.id === factory.id &&
            row.adapter === "oss_contributor" && row.status === "active" && !row.error);
        const sample = factory.example_key === "synthetic-parser-10" && attached &&
            factory.projects.includes("example/repo") &&
            ready.oss?.registrations.some(row => row.id === attached.registration &&
                row.example_key === factory.example_key && row.projects.includes("example/repo"));
        ossWork?.render(factory, Boolean(sample));
    }
    if (view === "work" && isNode) nodeWork?.render(factory, operations.marker?.installation === factory.id ?
        operations.result || activeCommand : null, factoryName(factory.id));
    if (view === "wizard") wizard?.render(wizardState, projectList);
    if ($("dialog").open && dialogCommand?.stillCurrent()) dialogCommand.refresh?.();
    if (focusAfterPair && factory) {
        focusAfterPair = false;
        $(view === "wizard" ? "wizard-heading" : view === "settings" ? "settings-heading" : isOSS ? "oss-heading" : isNode ? "node-heading" : mobileDetail && item ? "session-heading" : "work-heading").focus();
    }
}

function snapshot(state) {
    projectList = state.installations;
    recentSessions = state.recent_sessions || [];
    if (!savingTheme) applyTheme(state.theme);
    permissions = new Set(state.permissions);
    snapshotAt = Date.now();
    if (!project()) {
        factoryId = projectList[0]?.id || "";
        selectedId = "";
        mobileDetail = false;
    }
}

function ingest(page) {
    if (page.cursor < cursor || page.head < page.cursor || page.events.length !== page.cursor - cursor ||
        page.events.some((row, index) => row.seq !== cursor + index + 1)) {
        throw new Error("cursor_reset");
    }
    for (const row of page.events) {
        if (row.type === "oss_work") ossWork?.event(row.installation,row.data);
        if (row.type !== "session" || row.data.schema !== 1) continue;
        const id = key(row.installation, row.data.session);
        if (!sessionEvents.has(id)) sessionEvents.set(id, []);
        const rows = sessionEvents.get(id);
        rows.push(row);
    }
    cursor = page.cursor;
    synced = cursor === page.head;
    connection = synced ? "Local service online" : "Catching up…";
}

async function refresh() {
    if (polling) return;
    polling = true;
    try {
        if (!token) return;
        if (!snapshotAt || !synced) snapshot(await api("state"));
        const page = await api("events?after=" + cursor + "&wait=" + (synced ? 750 : 0));
        ingest(page);
        if (synced) {
            snapshot(await api("state"));
            const version = JSON.stringify(projectList.map((factory) => [factory.id, factory.control.version,
                factory.tasks?.map((task) => [task.task, task.version, task.admission])]));
            if (version !== choiceVersion || page.events.some((row) => ["wizard_changed","ready_factory"].includes(row.type))) {
                await refreshChoices();
                if (routeStates.length) choiceVersion = version;
            }
        }
        const item = session();
        if (item && !threadErrors.has(binding(item)) && (!threads.has(binding(item)) || drafts.get(binding(item))?.dirty ||
            page.events.some((row) => row.type === "session" && row.data.session === item.session &&
                row.installation === item.installation))) void loadConversation(item);
        if (operations.marker && !pending) {
            try {
                const result = await operations.observe();
                lookupUnconfirmed = false;
                if (result && terminal.has(result.status)) await finish(result);
            } catch {
                lookupUnconfirmed = Boolean(token);
            }
        }
    } catch (error) {
        if (error.message === "cursor_reset") {
            cursor = 0;
            sessionEvents.clear();
            inspected.clear();
            connection = "Recovering event history…";
        } else if (token) {
            connection = "Service unavailable";
        }
        synced = false;
    } finally {
        polling = false;
        render();
        if (token) pollTimer = setTimeout(refresh, synced ? 35 : connection === "Service unavailable" ? 900 : 65);
    }
}

let activeCommand = null;

async function finish(result) {
    if (handled === result.id) return;
    handled = result.id;
    if (result.action?.startsWith("oss_") && !isOSSRead(result.action)) ossWork?.outcome(result, activeCommand);
    if (result.status !== "succeeded") {
        if (result.action?.startsWith("wizard_")) wizard?.outcome(result);
        if (activeCommand?.action === "interrupt") stopRequests.delete(activeCommand.args.address.turn);
        return;
    }
    const command = activeCommand;
    const value = result.result;
    if (result.action?.startsWith("node_")) nodeWork?.outcome(result);
    if (result.action === "node_handoff" && view === "work" && project()?.id === result.installation) {
        render();
        $("node-evidence-heading")?.focus();
    }
    if (result.action?.startsWith("wizard_")) wizard?.outcome(result);
    if (result.action === "settings" || result.action?.startsWith("wizard_")) await refreshChoices();
    if (result.action === "wizard_install_ready" && value?.id) {
        const current = await api("state").catch(() => null);
        if (current) {
            snapshot(current);
            if (view === "wizard") openFactory(value.id);
        }
    }
    if (["open", "continue_draft"].includes(result.action) && factoryId === result.installation && value?.session) {
        if (result.action === "continue_draft") {
            const targetKey = binding({...value, installation: result.installation});
            drafts.delete(targetKey);
            threads.delete(targetKey);
        }
        selectedId = value.session;
        mobileResult = null;
        mobileDetail = true;
        filter = "all";
        view = "work";
        rememberScope();
    }
    if (result.action === "inspect" && command?.binding && value?.packet_hash === command.args.packet) {
        inspected.set(command.binding + "/" + command.args.packet, value);
        if (session() && binding(session()) === command.binding) {
            render();
            $("proof-title").focus();
        }
    }
    if (result.action === "review" && command?.binding) {
        const k = command.binding + "/" + command.args.packet;
        if (inspected.has(k)) inspected.set(k, {...inspected.get(k), decision: value.decision});
    }
    if (result.action === "submit") {
        if (value?.draft) {
            const id = binding({...value.draft.address, installation: result.installation});
            const local = drafts.get(id);
            if (!local || local.revision === value.draft.revision) {
                drafts.set(id, {revision: value.draft.revision, text: "", choice: null, consumed: true});
                if (composeKey === id) $("message").value = "";
            }
        }
        if (session()) void loadConversation(session());
    }
    if (result.action === "settings") modelKey = "";
    if (result.action === "input") {
        const current = await api("state").catch(() => null);
        if (current) snapshot(current);
    }
    if (!command || command.recovering) return;
    if (result.action === "continue_draft") notice = "Draft copied. Review it before sending.";
    if (result.action === "input") notice = "Amount saved.";
    if (result.action === "settings") notice = command.args.route_selection ? "Model preference saved." :
        command.args.route_block ? "Route access updated." : "Budget warning threshold saved.";
    operations.acknowledge();
    activeCommand = null;
}

async function runCommand(action, args, item, fromDialog = false, target = project()) {
    const factory = target;
    if (!available(action, factory)) return false;
    notice = "";
    pending = true;
    const command = {action, args, binding: item && binding(item), recovering: false};
    activeCommand = command;
    let operation;
    try {
        operation = operations.start({installation: factory.id, version: factory.control.version, action, args});
        if (action === "interrupt" && operations.marker) stopRequests.set(args.address.turn, operations.marker.id);
        render();
        const result = await operation;
        if (terminal.has(result.status)) await finish(result);
    } catch (error) {
        command.recovering = !error.refusedBeforeAdmission;
        if (error.refusedBeforeAdmission) {
            activeCommand = null;
            lookupUnconfirmed = false;
            const shownInline = ossWork?.refused(action, target.id, args, error);
            if (!shownInline) notice = "The service refused access before recording this request. Check the current access and reopen the action.";
            return false;
        }
        notice = messageFor(error);
    } finally {
        pending = false;
        if (fromDialog && $("dialog").open) $("dialog").close();
        render();
    }
}

for (const [id, operation] of Object.entries({
    check: () => operations.observe(),
    retry: () => operations.retry(),
    "close-expired": () => operations.closeExpired(),
    acknowledge: () => {
        operations.acknowledge();
        activeCommand = null;
        notice = "";
    },
})) {
    $(id).addEventListener("click", async () => {
        pending = true;
        renderRecovery();
        try {
            const result = await operation();
            lookupUnconfirmed = false;
            if (result && terminal.has(result.status)) await finish(result);
        } catch (error) {
            notice = messageFor(error);
        } finally {
            pending = false;
            render();
        }
    });
}

function field(id, label, choices, value) {
    const wrapper = el("div");
    const caption = el("label", label);
    caption.htmlFor = id;
    const input = el("select");
    input.id = id;
    input.required = true;
    input.append(...choices.map(([id, name]) => new Option(name, id)));
    if (value !== undefined) input.value = value;
    wrapper.append(caption, input);
    $("dialog-fields").append(wrapper);
    return input;
}

function startDialog({title, copy, action, item, task, confirm = actions[action], danger = false, focusTitle = false, restoreFocus, build, apply, target}) {
    const factory = target || project();
    if (!available(action, factory)) return;
    const stamp = JSON.stringify({factory: factory.id, version: factory.control.version,
        address: item && address(item), task: task?.version});
    const current = () => target ? projectList.find((row) => row.id === target.id) : project();
    const stillCurrent = () => JSON.stringify({factory: current()?.id, version: current()?.control.version,
        address: item && session() && address(session()), task: task && taskOf(current(), task.task)?.version}) === stamp;
    dialogTrigger = document.activeElement;
    currentDialogMenu = $("session-options").contains(dialogTrigger);
    if (currentDialogMenu) $("session-options").open = false;
    text($("dialog-title"), title);
    text($("dialog-copy"), copy);
    text($("dialog-note"), "");
    $("dialog-fields").replaceChildren();
    $("dialog-fields").classList.remove("oss-consent-fields");
    text($("confirm"), confirm);
    $("confirm").className = danger ? "danger confirm-danger" : "primary";
    $("confirm").disabled = false;
    delete $("dialog").dataset.modelPicker;
    dialogCommand = {action, item, args: build(), stillCurrent, apply, current, restoreFocus};
    const dialog = $("dialog");
    dialog.toggleAttribute("data-scope-first", focusTitle);
    $("dialog-title").toggleAttribute("autofocus", focusTitle);
    dialog.showModal();
    if (focusTitle) {
        $("dialog-title").focus({preventScroll:true});
        dialog.scrollTop = 0;
    } else (danger ? $("cancel") : $("dialog-fields").querySelector("select, input") || $("cancel")).focus();
}

$("dialog-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!dialogCommand) return;
    const {action, item, args, stillCurrent, apply, current} = dialogCommand;
    if (!available(action, current()) || !stillCurrent()) {
        text($("dialog-note"), "The session, task or service changed. Cancel and reopen this action with fresh state.");
        return;
    }
    const values = args();
    if (!values) return;
    if (apply) apply(values);
    else void runCommand(action, values, item, true, current());
});
$("confirm").addEventListener("focus", () => {
    if ($("dialog").dataset.modelPicker) requestAnimationFrame(() => {
        if (document.activeElement === $("confirm")) $("confirm").scrollIntoView({block:"nearest"});
    });
});
$("cancel").addEventListener("click", () => $("dialog").close());
$("dialog").addEventListener("close", () => {
    // An earlier close event can arrive after the next dialog has opened.
    if ($("dialog").open) return;
    const restore = dialogCommand?.restoreFocus;
    dialogCommand = null;
    const current = restore?.();
    if (current) current.focus();
    else if (currentDialogMenu) $("session-options").querySelector("summary").focus();
    else if (!restore && dialogTrigger?.isConnected && !dialogTrigger.disabled) dialogTrigger.focus();
    else if (view === "wizard") ($("wizard-stage") || $("wizard-heading")).focus();
    else if (!$("node-work").hidden) $("node-heading").focus();
    else if (!$("oss-work").hidden) $("oss-heading").focus();
    else if (!$("session-panel").hidden) $("session-heading").focus();
});

$("new").addEventListener("click", () => {
    const factory = project();
    startDialog({title: "Open a session", copy: "Choose an agent and task. Opening a session does not start a turn.", action: "open",
        build: () => {
            const role = field("open-role", "Agent role", Object.keys(factory.catalog.roles).map((id) => [id, roleName(id)]));
            const task = field("open-task", "Task", []);
            const route = field("open-model", "Session model", []);
            const seen = new Map();
            let menuVersion;
            route.disabled = route.parentElement.hidden = !permissions.has("settings");
            function describeChoice() {
                const inherited = routeState(project())?.effective[task.value]?.roles[role.value];
                const chosen = route.value === "@inherit" || !permissions.has("settings") ? inherited?.route : route.value;
                const model = factory.catalog.routes[chosen || factory.catalog.roles[role.value]?.default];
                const avail = routeState(project())?.roles[role.value]?.[chosen];
                $("confirm").disabled = !task.options.length || Boolean(avail && !avail.available);
                text($("dialog-note"), !task.options.length ? role.value === "reviewer" ? "This role needs a verified author result for the current input." :
                    taskOf(project(), "classify") ? "Set an amount in Settings before opening the author session." :
                        "This role has no eligible task." : !model ?
                    "No approved model is available." : routeName(model) + " · " +
                    (chosen === inherited?.route && route.value === "@inherit" ? routeSource(inherited?.source) : "Pinned when this session opens") +
                    (avail && !avail.available ? ". Choose another approved model or restore access in Settings." :
                        avail?.validation === "at_dispatch" ? ". The executor confirms availability when the turn starts." : "."));
            }
            function updateModel() {
                const current = route.value;
                const choices = approvedChoices(project(), role.value, "Use inherited model");
                patch(route, choices, () => choices.map(([id,label]) => new Option(label,id)));
                if (choices.some(([id]) => id === current)) route.value = current;
                describeChoice();
            }
            function updateTasks() {
                const latest = project();
                const previous = task.value;
                const tasks = latest.tasks.filter((row) => canOpen(latest, row, role.value));
                seen.clear();
                for (const row of tasks) seen.set(row.task, row.version);
                patch(task, tasks.map((row) => [row.task, taskTitle(row)]), () =>
                    tasks.map((row) => new Option(taskTitle(row), row.task)));
                if (seen.has(previous)) task.value = previous;
                updateModel();
            }
            role.addEventListener("change", updateTasks);
            task.addEventListener("change", updateModel);
            route.addEventListener("change", describeChoice);
            updateTasks();
            queueMicrotask(() => {
                if (dialogCommand?.action === "open") dialogCommand.refresh = () => {
                    const next = JSON.stringify([project().tasks.map((row) => [row.task,row.version,row.admission]), routeState(project())]);
                    if (menuVersion !== next && !pending) {
                        menuVersion = next;
                        updateTasks();
                    }
                };
            });
            return () => {
                const current = taskOf(project(), task.value);
                if (current && seen.get(task.value) === current.version) return {
                    role: role.value, task: task.value, version: current.version,
                    ...(permissions.has("settings") && route.value !== "@inherit" ? {route:route.value} : {}),
                };
                text($("dialog-note"), "The task revision changed. Cancel and choose it again.");
                return null;
            };
        },
    });
});

$("turn-model").addEventListener("click", () => {
    const item = session();
    const factory = project();
    const task = taskOf(factory, item.task);
    const state = routeState(factory);
    const pin = item.route || factory.catalog.roles[item.role].default;
    const current = factory.catalog.routes[pin];
    const draft = drafts.get(binding(item));
    const canChoose = permissions.has("settings");
    startDialog({title: "Model for the next turn", copy: "Session model: " + routeName(current) +
        ". A one-turn choice is saved with this draft.", action: canChoose ? "settings" : "submit", item, task, confirm:"Use for next turn",
        build: () => {
            const choices = canChoose ? approvedChoices(factory, item.role, "Use session model") : [["@inherit", "Use session model"]];
            const selected = draft?.choice?.once ? draft.choice.route : "@inherit";
            const needsConfirmation = draftModelProblem(factory, item, draft);
            const choice = field("turn-route", "Approved model and reasoning",
                needsConfirmation ? [["", "Choose a model"], ...choices] : choices,
                needsConfirmation ? "" : selected);
            if (!choice.value && !needsConfirmation) choice.value = "@inherit";
            const modelPreview = el("output",undefined,"model-preview");
            modelPreview.htmlFor = choice.id;
            modelPreview.id = "turn-model-preview";
            choice.setAttribute("aria-describedby",modelPreview.id);
            choice.parentElement.append(modelPreview);
            $("dialog").dataset.modelPicker = "true";
            const separate = () => choice.value && choice.value !== "@inherit" &&
                factory.catalog.routes[choice.value]?.connection !== current?.connection;
            const update = () => {
                const selectedRoute = choice.value === "@inherit" ? pin : choice.value;
                const offered = state.roles[item.role]?.[selectedRoute];
                modelPreview.textContent = selectedRoute ? (choice.value === "@inherit" ? "Session model · " :
                    "Next turn only · ") + routeName(factory.catalog.routes[selectedRoute]) : "";
                text($("confirm"), separate() ? "Open separate session" : "Use for next turn");
                $("confirm").disabled = !choice.value || !offered?.available || separate() && !available("open");
                text($("dialog-note"), separate() ?
                    "This route uses another connection. Open a fresh session with no copied conversation or draft. It will wait for your input." :
                    !offered?.available ? "This route is unavailable. Choose another approved model." :
                    offered.validation === "at_dispatch" ? "The executor checks the model and reasoning level when you send." :
                    "Available in the factory’s local inventory.");
            };
            choice.addEventListener("change", update);
            update();
            return () => ({route: choice.value, separate: separate()});
        },
        apply: ({route, separate}) => {
            if (separate) {
                void runCommand("open", {role:item.role, task:item.task, version:task.version, route}, item, true);
                return;
            }
            updateDraft(item, $("message").value, modelChoice(factory, route === "@inherit" ? pin : route, route !== "@inherit"), true);
            $("dialog").close();
            render();
        },
    });
});

$("route-preferences").addEventListener("click", () => {
    const factory = project(), state = routeState(factory);
    startDialog({title:"Model preferences", copy:"New sessions inherit from the current task, role, factory or registered default, in that order.",
        action:"settings", confirm:"Save preference", build:() => {
            const scope = field("preference-scope", "Applies to", [["installation","Factory default"],["role","Agent role"],["task","Task and role"]]);
            const role = field("preference-role", "Agent role", Object.keys(factory.catalog.roles).map((id) => [id,roleName(id)]));
            const task = field("preference-task", "Current task", []);
            const route = field("preference-route", "Model and reasoning", []);
            function update() {
                const level = scope.value;
                role.disabled = role.parentElement.hidden = level === "installation";
                task.disabled = task.parentElement.hidden = level !== "task";
                const tasks = Object.entries(state.effective).filter(([,value]) => Object.hasOwn(value.roles,role.value));
                const previous = task.value;
                task.replaceChildren(...tasks.map(([id]) => new Option(taskTitle(taskOf(factory,id)),id)));
                if (tasks.some(([id]) => id === previous)) task.value = previous;
                const prefs = state.preferences;
                const taskChoice = prefs.tasks?.[task.value]?.[role.value];
                const saved = level === "installation" ? prefs.installation : level === "role" ? prefs.roles[role.value] :
                    taskChoice?.version === taskOf(factory,task.value)?.version ? taskChoice?.route : null;
                const choices = level === "installation" ?
                    [["@inherit","Use registered defaults"], ...Object.keys(factory.catalog.routes)
                        .filter((id) => Object.values(state.roles).some((options) => options[id]?.available))
                        .map((id) => [id,routeName(factory.catalog.routes[id])])] :
                    approvedChoices(factory,role.value,"Restore inheritance",true);
                route.replaceChildren(...choices.map(([id,label]) => new Option(label,id)));
                if (saved && !choices.some(([id]) => id === saved)) route.add(new Option(routeName(factory.catalog.routes[saved]) + " · Unavailable", saved));
                route.value = saved || "@inherit";
                $("confirm").disabled = level === "task" && !task.value;
                const current = state.effective[task.value]?.roles[role.value];
                text($("dialog-note"), level !== "installation" && current ?
                    "Effective for this task: " + routeName(factory.catalog.routes[current.route]) + " · " + routeSource(current.source) + "." :
                    "A factory preference applies only to roles that allow its route.");
            }
            for (const field of [scope,role,task]) field.addEventListener("change",update);
            update();
            return () => ({route_selection:{scope:scope.value, route:route.value === "@inherit" ? null : route.value,
                ...(scope.value === "installation" ? {} : {role:role.value}),
                ...(scope.value === "task" ? {task:task.value,task_version:taskOf(factory,task.value).version} : {})}});
        },
    });
});

$("route-access").addEventListener("click", () => {
    const factory = project(), state = routeState(factory);
    startDialog({title:"Route access", copy:"Block future dispatches to a route or to a whole connection. Started turns can still report their result.",
        action:"settings", confirm:"Save access", build:() => {
            const scope = field("access-scope", "Applies to", [["route","Model route"],["connection","Executor connection"]]);
            const target = field("access-target", "Registered route or connection", []);
            const status = field("access-status", "Access", [["allow","Allow"],["block","Block"]]);
            function updateStatus() {
                const blocked = scope.value === "route" ? state.blocked : state.blocked_connections;
                status.value = (blocked || []).includes(target.value) ? "block" : "allow";
                text($("dialog-note"), status.value === "block" ? "Currently blocked by the owner." : "Currently permitted by the owner. Role and inventory checks still apply.");
            }
            function update() {
                const routes = Object.entries(factory.catalog.routes);
                const choices = scope.value === "route" ? routes.map(([id,route]) => [id,routeName(route) + " · " + route.connection]) :
                    [...new Set(routes.map(([,route]) => route.connection))].map((id) => [id,id]);
                target.replaceChildren(...choices.map(([id,label]) => new Option(label,id)));
                $("confirm").disabled = !choices.length;
                updateStatus();
            }
            scope.addEventListener("change",update);
            target.addEventListener("change",updateStatus);
            update();
            return () => ({route_block:{[scope.value]:target.value,blocked:status.value === "block"}});
        },
    });
});

$("rule-input").addEventListener("click", () => {
    const task = taskOf(project(), "classify");
    startDialog({title:"Set an amount to check",copy:"Enter a whole number from 0 to 10,000. Save it, then open an author session and run the check.",
        action:"input",task,confirm:"Save amount",build:() => {
            const label = el("label","Amount"), field = el("input");
            label.htmlFor = field.id = "classification-amount";
            Object.assign(field,{type:"number",min:"0",max:"10000",required:true});
            $("dialog-fields").append(label,field);
            return () => ({version:task.version,amount:field.valueAsNumber});
        },
    });
});

$("rebind").addEventListener("click", () => $("route").click());
$("route").addEventListener("click", () => {
    const factory = project();
    const item = session();
    startDialog({title: "Change this session’s task", copy: "The role stays " + item.role +
        ". Earlier activity stays in the session history.", action: "route", item,
        build: () => {
            const availableTasks = factory.tasks.filter((row) => canOpen(factory, row, item.role) &&
                (row.task !== item.task || row.version !== item.plan_version));
            const selection = field("route-task", "Task and current revision",
                availableTasks.map((row) => [row.task, taskTitle(row)]));
            if (!availableTasks.length) {
                text($("dialog-note"), "There is no other eligible task or revision for this role.");
                $("confirm").disabled = true;
            }
            return () => {
                const original = taskOf(factory, selection.value);
                const current = taskOf(project(), selection.value);
                if (current && original?.version === current.version) {
                    return {address: address(item), task: current.task, version: current.version};
                }
                text($("dialog-note"), "The task revision changed. Cancel and choose it again.");
                return null;
            };
        },
    });
});

function editTask(id) {
    const task = taskOf(project(), id);
    if (!task?.editable || !task.criterion) return;
    const criterion = task.criterion;
    startDialog({title: "Edit task goal", copy: "A new goal creates a task revision. Earlier verification and review become historical.",
        action: "edit", task, build: () => {
            const choices = criterion.allowed_queues.map((value) => [value, value]);
            const queue = field("goal-queue", "Expected queue for “" + criterion.topic + "”", choices,
                criterion.confirmed ? criterion.queue : undefined);
            function setGoal() {
                text($("dialog-note"), goalText(criterion, queue.value));
                $("confirm").disabled = criterion.confirmed && queue.value === criterion.queue;
            }
            queue.addEventListener("change", setGoal);
            setGoal();
            return () => ({task: task.task, version: task.version, criterion: {kind: "route_queue", queue: queue.value}});
        },
    });
}

$("edit").addEventListener("click", () => editTask(session().task));
const confirmations = {
    stop: ["interrupt", "Request a stop?", "The service will send a stop request to this turn. The activity report will show whether the executor stopped."],
    revoke: ["revoke", "Revoke this session?", "This withdraws the session’s authority. Work already sent can still report effects. You cannot undo revocation."],
    "close-session": ["close", "Close this session?", "Closing ends this idle session. Its activity stays available. Open a new session to do more work."],
};
for (const [id, [action, title, copy]] of Object.entries(confirmations)) {
    $(id).addEventListener("click", () => {
        const item = session();
        startDialog({title, copy, action, item, danger: true, build: () => () => ({address: address(item)})});
    });
}

$("inspect").addEventListener("click", () => {
    const item = session();
    const packet = verification(item)?.data.data.packet_hash;
    if (packet) void runCommand("inspect", {address: address(item), packet}, item);
});

$("reviewer-session").addEventListener("click", () => {
    const factory = project();
    const item = session();
    const task = taskOf(factory, item.task);
    const packet = verification(item)?.data.data.packet_hash;
    const {target, eligible, mayOpen} = reviewDestination(factory, task, packet);
    if (eligible) selectSession(eligible.session);
    else if (mayOpen && !factory.control.paused) void runCommand("open", target);
});

for (const [id, decision] of [["approve", "approved"], ["reject", "rejected"]]) {
    $(id).addEventListener("click", () => {
        const item = session();
        const task = taskOf(project(), item.task);
        const packet = verification(item)?.data.data.packet_hash;
        startDialog({title: id === "approve" ? "Approve the checked result?" : "Reject the checked result?",
            copy: "The service reruns the product check against this packet before recording your decision. The product table stays unchanged.",
            action: "review", item, task, confirm: id === "approve" ? "Approve result" : "Reject result", danger: id === "reject",
            build: () => {
                text($("dialog-note"), "Packet " + packet);
                return () => {
                    const gate = taskOf(project(), item.task)?.independent_review;
                    if (id === "approve" && gate && (gate.packet !== packet || !gate.ready)) {
                        text($("dialog-note"), "The independent check is no longer current. Return to the result to review again.");
                        return null;
                    }
                    if (verification(session())?.data.data.packet_hash === packet) return {address: address(item), packet, decision};
                    text($("dialog-note"), "A newer result arrived. Cancel and inspect the current packet.");
                    return null;
                };
            },
        });
    });
}

const thread = $("thread");
thread.addEventListener("scroll", () => {
    followLatest = thread.scrollHeight - thread.clientHeight - thread.scrollTop < 26;
}, {passive: true});
function updateMessageShortcut() {
    const detail = $("detail");
    const input = $("message");
    const shortcut = $("jump-to-message");
    const available = input.checkVisibility() && !input.disabled;
    const bottom = Math.min(detail.getBoundingClientRect().bottom, innerHeight);
    const belowViewport = $("send").getBoundingClientRect().bottom + detail.scrollTop > bottom + 1;
    if (document.activeElement !== shortcut) shortcut.hidden = !available || !belowViewport;
}

const conversationResize = new ResizeObserver((entries) => {
    if (followLatest && entries.some(({target}) => target === thread)) thread.scrollTop = thread.scrollHeight;
    updateMessageShortcut();
});
for (const id of ["thread", "compose", "detail"]) conversationResize.observe($(id));
$("jump-to-message").addEventListener("click", () => {
    $("message").focus({preventScroll:true});
    const compose = $("compose");
    const viewport = window.visualViewport?.height ?? window.innerHeight;
    (compose.getBoundingClientRect().height + 12 <= viewport ? compose : $("message"))
        .scrollIntoView({block:"nearest"});
});
$("earlier").addEventListener("click", () => {
    followLatest = false;
    historySize = Math.max(historySize, $("messages").childElementCount) + 24;
    historyStart = null;
    render();
    thread.scrollTop = 0;
});
$("restore-draft").addEventListener("click", () => {
    const item = session();
    const saved = item && drafts.get(binding(item))?.earlierText;
    if (!saved || draftLocked(item)) return;
    $("message").value = saved;
    updateDraft(item, saved, null);
    render();
    $("turn-model").focus();
});

$("message").addEventListener("input", () => {
    const item = session();
    if (!item || draftLocked(item)) return;
    const draft = drafts.get(binding(item));
    const choice = draft?.choice || (draft?.text || draft?.earlierText ? null : defaultDraftChoice(project(), item));
    updateDraft(item, $("message").value, choice);
});

$("compose").addEventListener("submit", async (event) => {
    event.preventDefault();
    const item = session();
    if ($("send").disabled || !item) return;
    const factory = project();
    const status = statusOf(factory, item);
    const message = $("message").hidden ? "" : $("message").value.trim();
    if (!status.isAuthor && !message) {
        text($("message-status"), "Enter a message for this session.");
        $("message").focus();
        return;
    }

    const id = binding(item);
    let draft = drafts.get(id);
    if (!draft?.choice) draft = updateDraft(item, message, defaultDraftChoice(factory, item));
    if (!draft.choice || draftModelProblem(factory, item, draft)) return;
    if (draft.dirty && !await saveDraft(item, draft)) {
        text($("draft-state"), "Draft not saved. Review its text and model before sending.");
        return;
    }

    const current = session();
    if (!current || binding(current) !== id || current.turn !== item.turn || drafts.get(id) !== draft ||
        draftModelProblem(project(), current, draft) || statusOf(project(), current).blocked) return;
    void runCommand("submit", {address: address(current), text: message, mode: status.active ? "steer" : "queue",
        draft_revision: draft.revision, ...(draft.choice.once ? {route: draft.choice.route} : {})}, current);
});

$("admissions-toggle").addEventListener("click", () => {
    const paused = project().control.paused;
    if (paused) void runCommand("resume", {});
    else startDialog({title: "Pause work?", copy: "Already sent work can still report its result.",
        action: "pause", build: () => () => ({})});
});
$("quota").addEventListener("submit", (event) => {
    event.preventDefault();
    const value = $("quota-value").valueAsNumber;
    if (Number.isInteger(value)) void runCommand("settings", {quota_threshold: value});
});

for (const mode of ["work", "settings"]) {
    $(mode + "-nav").addEventListener("click", () => {
        if (mode === "work" && drawer.open && view === "work" && session()) {
            drawer.close("session");
            return;
        }
        if (drawer.open) drawer.close("navigate");
        view = mode;
        mobileDetail = false;
        rememberScope();
        render();
        const kind = project()?.kind;
        $(mode === "settings" ? "settings-heading" : kind === "oss_contributor" ? "oss-heading" :
            kind === "node_migration" ? "node-heading" : "work-heading").focus();
    });
}
$("context-toggle").addEventListener("click", () => {
    const panel = $("inspector");
    panel.hidden = !panel.hidden;
    $("context-toggle").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) $("task-context").focus({preventScroll: true});
});
const drawer = $("session-drawer");
const drawerBreakpoint = matchMedia("(width < 768px)");
let drawerTrigger;
for (const id of ["show-sessions", "surface-menu"]) {
    $(id).addEventListener("click", () => {
        if (!drawerBreakpoint.matches || drawer.open) return;
        drawerTrigger = $(id);
        $("drawer-workspace").append($("roster"));
        drawer.returnValue = "";
        drawer.showModal();
        const selected = $("roster").querySelector('[data-session][aria-current="true"], [aria-current="page"]');
        if (selected?.getClientRects().length) selected.focus();
    });
}
$("dismiss-sessions").addEventListener("click", () => drawer.close());
drawer.addEventListener("click", (event) => {
    if (event.target !== drawer) return;
    const bounds = drawer.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) drawer.close();
});
drawer.addEventListener("close", () => {
    const roster = $("roster");
    // A queued close event can arrive after the same dialog has reopened.
    if (drawer.open || !drawer.contains(roster)) return;
    $("workspace").prepend(roster);
    if (drawer.returnValue === "session") $("session-heading").focus({preventScroll: true});
    else if (drawer.returnValue !== "navigate") {
        const fallback = drawerBreakpoint.matches ? $("surface-menu") : $("navigation").querySelector('[aria-current="page"]');
        const target = drawerTrigger?.getClientRects().length ? drawerTrigger : fallback;
        target?.focus({preventScroll: true});
    }
});
drawerBreakpoint.addEventListener("change", () => {
    if (!drawerBreakpoint.matches && drawer.open) drawer.close();
    placeSessionChrome(Boolean(token), document.body.hasAttribute("data-session-sample"));
});
window.visualViewport?.addEventListener("resize", () => {
    const viewport = window.visualViewport;
    const height = drawerBreakpoint.matches && viewport.scale === 1 && viewport.height < window.innerHeight - 1 ?
        `${viewport.height}px` : "";
    document.body.style.setProperty("--session-viewport", height);
});

$("sessions-switch").addEventListener("click", () => $("back").click());
$("back").addEventListener("click", () => {
    mobileDetail = false;
    rememberScope();
    render();
    const row = [...$("list").querySelectorAll("button")].find((button) => button.dataset.session === selectedId);
    (row || $("work-heading")).focus();
});
for (const id of ["installation", "settings-installation", "node-installation", "oss-installation"]) {
    $(id).addEventListener("change", () => {
        factoryId = $(id).value;
        selectedId = "";
        mobileDetail = false;
        $("inspector").hidden = true;
        $("context-toggle").setAttribute("aria-expanded", "false");
        rememberScope();
        render();
    });
}
for (const id of ["empty-action", "mobile-start"]) {
    $(id).addEventListener("click", () => {
        if (project().control.paused) $("settings-nav").click();
        else $("new").click();
    });
}
document.addEventListener("pointerdown", (event) => {
    const menu = $("session-options");
    if (menu.open && !menu.contains(event.target)) menu.open = false;
});
document.addEventListener("keydown", (event) => {
    const menu = $("session-options");
    if (event.key === "Escape" && menu.open && !$("dialog").open) {
        menu.open = false;
        menu.querySelector("summary").focus();
    }
});
$("filter").addEventListener("change", () => {
    filter = $("filter").value;
    rememberScope();
    render();
});
function applyTheme(value) {
    savedTheme = ["light", "dark"].includes(value) ? value : "system";
    $("theme").value = savedTheme;
    document.documentElement.dataset.theme = savedTheme;
}
$("theme").addEventListener("change", async () => {
    if (!token || savingTheme) return;
    const wanted = $("theme").value;
    const credential = token;
    savingTheme = true;
    $("theme").disabled = true;
    applyTheme(wanted);
    try {
        const result = await api("console/theme", {theme:wanted});
        if (token === credential) applyTheme(result.theme);
    } catch {
        if (token === credential) {
            applyTheme((await api("state").catch(() => null))?.theme);
            notice = "Theme save could not be confirmed.";
            render();
        }
    } finally {
        savingTheme = false;
        $("theme").disabled = false;
    }
});
applyTheme("system");

const demoBadge = document.querySelector(".demo");
document.addEventListener("pointerdown", event => {
    if (demoBadge.open && !demoBadge.contains(event.target)) demoBadge.open = false;
});
document.addEventListener("keydown", event => {
    if (event.key === "Escape" && demoBadge.open && !$("dialog").open) {
        demoBadge.open = false;
        demoBadge.querySelector("summary").focus();
    }
});

$("continue-draft").addEventListener("click", () => {
    const source = session();
    const draft = source && drafts.get(binding(source));
    const factory = project();
    const candidates = source ? draftDestinations(factory, source, draft) : [];
    if (!candidates.length) return;
    const keep = draftExecutorAvailable(factory, source, draft.choice);
    startDialog({title:"Copy saved draft?", copy:keep ? "The original stays here. You can edit the copy before sending." :
        "The saved executor is unavailable. Choose a new session and model for an unsent copy. The original stays here.",
        action:"continue_draft", confirm:"Copy draft", item:source, target:factory,
        build:() => {
            const choices = candidates.map(item => [item.session, "Session " + item.session.slice(0, 4) +
                (keep ? "" : " · " + routeName(factory.catalog.routes[item.route]))]);
            const selector = field("draft-destination", keep ? "Destination session" : "Destination session and model",
                keep ? choices : [["","Choose a session and model"], ...choices]);
            const target = () => candidates.find(item => item.session === selector.value);
            const update = () => {
                const model = keep ? draft.choice : factory.catalog.routes[target()?.route];
                text($("dialog-note"), model ? "Executor: " + routeName(model) + " via " + model.connection : "");
                $("confirm").disabled = !target();
            };
            selector.addEventListener("change", update);
            update();
            return () => target() && {source:address(source), address:address(target()), revision:draft.revision,
                ...(!keep ? {destination_route:target().route} : {})};
        }});
});

$("pair").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("pair").querySelector("button");
    button.disabled = true;
    try {
        const result = await api("pair", {code: $("code").value.trim(), previous_token: launchScope ? null : storage.getItem(tokenKey)});
        if (!result.resumed) {
            wizard?.clear(true);
            ossWork?.forgetAddresses();
            storage.removeItem("factory-operation-v1");
            for (const name of Object.keys(storage)) {
                if (name.startsWith("switchyard-draft-model-v1/")) storage.removeItem(name);
            }
            operations = new Operations(storage, api);
            factoryId = "";
            selectedId = "";
            mobileDetail = false;
            view = "work";
            rememberScope();
        }
        focusAfterPair = true;
        text($("pair-feedback"), "");
        $("code").removeAttribute("aria-invalid");
        storage.setItem(tokenKey, result.token);
        token = result.token;
        pairedBefore = true;
        connection = "Connecting…";
        notice = "";
        snapshotAt = 0;
        clearTimeout(pollTimer);
        void refresh();
    } catch (error) {
        text($("pair-feedback"), error.status === 401 ? "Enter the current unused code from the local launcher or service." : messageFor(error));
        $("code").setAttribute("aria-invalid", "true");
        $("code").focus();
    } finally {
        $("code").value = "";
        button.disabled = false;
        render();
    }
});

async function ossObservation(factory,action,args) {
    if (!isOSSRead(action) || !synced || !permissions.has(action)) throw Error("unavailable");
    const credential = token;
    const id = "observe-" + crypto.randomUUID();
    let row = await api("commands",{id, installation:factory.id, version:factory.control.version,
        expires_at:Date.now()+30000, action,args});
    for (let retries=0; row.status==="accepted" && retries<70 && token===credential; retries++) {
        await new Promise(resolve=>setTimeout(resolve,130));
        row = await api("commands/"+id);
    }
    return row;
}

ossWork = createOSS({root:$("oss-body"),picker:$("oss-section"),mode:$("oss-mode"),
    el,icon,available,observe:ossObservation,rerender:render,
    send:(action,args,target)=>runCommand(action,args,undefined,false,target),
    privateDraft:(path,body,method)=>api("oss-hint-drafts/"+path,body,method),
    addressStorage:storage,
    confirm:(target,action,args,prompt)=>startDialog({...prompt,action,target,focusTitle:true,
        confirm:prompt.confirm || "Confirm",
        restoreFocus:()=>$(prompt.trigger),
        build:()=>{
            $("dialog-fields").classList.toggle("oss-consent-fields", Boolean(prompt.content));
            if (prompt.content) $("dialog-fields").append(prompt.content());
            if(prompt.details) {
                const list=el("ul");list.append(...prompt.details.map(item=>el("li",String(item))));
                $("dialog-fields").append(list);
            }
            return ()=>args;
        }}),
});

nodeWork = createNodeWork({root:$("node-body"), el, icon, title:$("node-heading"), state:$("node-state"), available,
    dispatch:(action,args,target) => void runCommand(action,args,undefined,false,target),
    confirm:(target,action,args,prompt) => startDialog({...prompt, action, target, focusTitle:action === "node_approve",
        restoreFocus: action === "node_approve" ? () => {
            const latest = project();
            const button = $("node-approve");
            return view === "work" && latest?.id === target.id && latest.status?.campaign?.id === args.campaign &&
                button?.checkVisibility() && !button.disabled ? button : null;
        } : undefined,
        build:() => {
        if (prompt.scope) {
            const list = el("ul");
            list.append(...prompt.scope.map((label) => el("li", label)));
            const versions = el("div", undefined, "node-consent-versions");
            if (prompt.sourcePairs?.length) {
                const source = el("p");
                source.append(el("span", "From ", "muted"), el("strong", prompt.sourcePairs.join(", ")));
                versions.append(source);
            }
            const targetPair = el("p");
            targetPair.append(el("span", "Target ", "muted"), el("strong", prompt.targetPair));
            versions.append(targetPair);
            $("dialog-fields").append(versions, list,
                el("p", "Only independently verified packages go to local inboxes.", "fine muted"));
        }
        return () => {
            const latest = project();
            if (latest?.id !== target.id || args.campaign !== (action === "node_revoke" ?
                latest.campaign_binding : latest.status?.campaign?.id)) {
                text($("dialog-note"), "The campaign changed. Reopen the action to check the current plan.");
                return null;
            }
            return args;
        };
    }})});
wizard = createWizard({el, root:$("wizard-body"), available, details, icon, roleName, factoryName, choose:openFactory,
    dispatch:(action,args,target) => {
        if (["wizard_revoke", "wizard_interrupt"].includes(action)) {
            const revoke = action === "wizard_revoke";
            startDialog({title: revoke ? "Revoke trial access?" : "Stop this trial?", action, target, danger: true,
                copy: revoke ? "The executor may still reply. Its late result cannot be approved. Recorded usage stays with the trial." :
                    "The executor will receive a stop request. Wait for its terminal report to confirm the outcome.",
                build: () => () => args});
        } else void runCommand(action,args,undefined,false,target);
    }});
$("wizard-nav").addEventListener("click", () => {
    if (drawer.open) drawer.close("navigate");
    view = "wizard";
    rememberScope();
    render();
    $("wizard-heading").focus();
    void refreshChoices().then(render);
});
$("history-retry").addEventListener("click", () => {
    const item = session();
    if (item) {
        void loadConversation(item, true);
        render();
    }
});
for (const [id, result] of [["result-conversation", false], ["result-evidence", true]]) {
    $(id).addEventListener("click", () => {
        mobileResult = result;
        render();
        if (result) $("proof-title").focus();
        else $("thread").focus();
    });
}

render();
if (token) void refresh();
