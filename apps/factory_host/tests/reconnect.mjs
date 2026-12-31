import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {setTimeout as wait} from "node:timers/promises";

const {origin, token, draft} = JSON.parse(readFileSync(0, "utf8"));
const asset = await fetch(origin + "/operations.js");
assert.equal(asset.status, 200);
assert.equal(asset.headers.get("content-type"), "text/javascript; charset=utf-8");
const {Operations} = await import("data:text/javascript;base64," + Buffer.from(await asset.text()).toString("base64"));

const storage = new class {
    data = new Map();
    getItem(key) { return this.data.get(key) ?? null; }
    setItem(key, value) { this.data.set(key, value); }
    removeItem(key) { this.data.delete(key); }
}();

let original;
let posts = 0;
async function api(path, body) {
    const headers = {Authorization: "Bearer " + token};
    const options = {headers};
    if (body !== undefined) {
        options.method = "POST";
        headers.Origin = origin;
        headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(body);
    }
    const response = await fetch(origin + "/api/v1/" + path, options);
    if (path === "commands" && body !== undefined && ++posts === 1) {
        assert.equal(response.status, 202);
        await response.body.cancel();
        original = body;
        throw new TypeError("Response lost by client");
    }
    const result = await response.json();
    if (!response.ok) throw Object.assign(new Error(result.error), {status: response.status});
    return result;
}

const blocked = new Operations({
    getItem: () => null,
    setItem: () => { throw new Error("storage denied"); }
}, api);
await assert.rejects(blocked.start(draft), /storage denied/);
await assert.rejects(blocked.retry(), /original_request_unavailable/);
assert.equal(posts, 0);

let document = new Operations(storage, api);
await assert.rejects(document.start(draft), /Response lost/);
assert.equal(storage.data.size, 1);
const marker = JSON.parse([...storage.data.values()][0]);
assert.deepEqual(Object.keys(marker).sort(), ["expires_at", "id", "installation"]);
assert(!JSON.stringify(marker).includes(token));
assert(!JSON.stringify(marker).includes(draft.args.text));
document = new Operations(storage, api);
assert.equal(document.envelope, null);
await assert.rejects(document.start(draft), /previous_operation_unresolved/);
await assert.rejects(document.retry(), /original_request_unavailable/);
let outcome;
for (let n = 0; n < 100; ++n) {
    outcome = await document.observe();
    if (outcome?.status === "succeeded") break;
    await wait(25);
}
assert.equal(outcome.status, "succeeded");
assert.equal(outcome.id, original.id);
assert.equal(posts, 1);
assert.equal((await api("commands", original)).result.turn, outcome.result.turn);
await assert.rejects(api("commands", {...original, args: {...original.args, text: "changed"}}), /command_conflict/);
document.acknowledge();
assert.equal(storage.data.size, 0);
