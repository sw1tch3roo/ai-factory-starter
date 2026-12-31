import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {createInterface} from "node:readline";
import {setTimeout as delay} from "node:timers/promises";

const channel = createInterface({input: process.stdin});
const input = channel[Symbol.asyncIterator]();
const first = JSON.parse((await input.next()).value);
const browser = spawn(first.chrome, [
    "--headless", "--no-sandbox", "--disable-gpu", "--disable-background-networking",
    "--no-proxy-server", "--use-mock-keychain", "--disable-sync", "--disable-component-update",
    "--no-first-run", "--disable-features=OptimizationHints,MediaRouter", "--remote-debugging-pipe",
    "--user-data-dir=" + first.profile,
], {stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"]});
const pending = new Map();
const external = [];
const faults = [];
let serial = 0;
let session;
let data = "";
browser.stdio[4].setEncoding("utf8");
browser.stdio[4].on("data", chunk => {
    data += chunk;
    while (data.includes("\0")) {
        const end = data.indexOf("\0");
        const event = JSON.parse(data.slice(0, end));
        data = data.slice(end + 1);
        if (event.id) {
            pending.get(event.id)?.(event);
            pending.delete(event.id);
        } else if (event.method === "Network.requestWillBeSent") {
            const url = event.params.request.url;
            if (!url.startsWith(first.address + "/") && url !== "about:blank") external.push("external");
        } else if (event.method === "Runtime.exceptionThrown") faults.push("browser error");
    }
});

function command(method, params = {}, page = true) {
    const id = ++serial;
    return new Promise((resolve, reject) => {
        pending.set(id, message => message.error ? reject(Error(method)) : resolve(message.result));
        browser.stdio[3].write(JSON.stringify({id, method, params, ...(page && {sessionId:session})}) + "\0");
        setTimeout(() => {
            if (pending.delete(id)) reject(Error("Timed out: " + method));
        }, 12000).unref();
    });
}

async function evaluate(expression) {
    const result = await command("Runtime.evaluate", {expression, returnByValue:true, awaitPromise:true});
    if (result.exceptionDetails) throw Error("Browser evaluation failed");
    return result.result.value;
}

async function until(predicate, label) {
    const end = Date.now() + 15000;
    while (Date.now() < end) {
        if (await predicate()) return;
        await delay(40);
    }
    throw Error("Timed out: " + label);
}

const element = id => "document.getElementById(" + JSON.stringify(id) + ")";
const visible = id => evaluate(element(id) + "?.checkVisibility()");
const contains = (id, value) => until(() => evaluate(element(id) + "?.textContent.includes(" +
    JSON.stringify(value) + ")"), id + " text");

async function click(id) {
    await until(() => evaluate(element(id) + "?.checkVisibility() && !" + element(id) + ".disabled"), id);
    const position = await evaluate(`(() => {const node = ${element(id)}; node.scrollIntoView({block:"nearest"});
        const r = node.getBoundingClientRect(); return {x:r.left+r.width/2, y:r.top+r.height/2};})()`);
    for (const type of ["mousePressed", "mouseReleased"]) {
        await command("Input.dispatchMouseEvent", {type, ...position, button:"left", clickCount:1});
    }
}

async function type(id, text) {
    await evaluate(element(id) + '.focus()');
    await command("Input.insertText", {text});
}

async function openTab() {
    const {targetId} = await command("Target.createTarget", {url:"about:blank"}, false);
    ({sessionId:session} = await command("Target.attachToTarget", {targetId, flatten:true}, false));
    for (const method of ["Page.enable", "Runtime.enable", "Network.enable"]) await command(method);
    await command("Emulation.setDeviceMetricsOverride", {width:1440, height:1040, deviceScaleFactor:1, mobile:false});
    await command("Page.navigate", {url:first.address});
    await until(() => visible("pair"), "private pairing form");
    assert.equal(await evaluate('sessionStorage.getItem("factory-token")'), null);
    return targetId;
}

async function pair(code) {
    await type("code", code);
    await evaluate('document.getElementById("pair").requestSubmit()');
    await contains("connection", "Local service online");
}

try {
    const tab = await openTab();
    await pair(first.code);
    await click("settings-nav");
    await click("admissions-toggle");
    await contains("settings-admission", "Eligible agents can start work.");
    await click("work-nav");
    await click("new");
    await evaluate('document.getElementById("open-role").value = "author"; document.getElementById("open-role").dispatchEvent(new Event("change",{bubbles:true}))');
    await click("confirm");
    await until(() => visible("message"), "author composer");
    await command("Emulation.setDeviceMetricsOverride", {width:390, height:844, deviceScaleFactor:1, mobile:false});
    await click("show-sessions");
    assert(await evaluate(`new Promise(resolve => {
        const drawer = document.getElementById("session-drawer");
        drawer.addEventListener("close", () => {
            const roster = document.getElementById("roster");
            resolve(drawer.open && drawer.contains(roster) &&
                roster.querySelector(".session-row").checkVisibility() &&
                roster.contains(document.activeElement));
        }, {once:true});
        drawer.close();
        document.getElementById("show-sessions").click();
    })`), "A late close event must leave the reopened roster and focus in the drawer");
    for (const type of ["keyDown", "keyUp"])
        await command("Input.dispatchKeyEvent", {type, key:"Escape", code:"Escape", windowsVirtualKeyCode:27});
    await until(() => evaluate(`
        !document.getElementById("session-drawer").open &&
        document.getElementById("roster").parentElement.id === "workspace" &&
        document.activeElement.id === "show-sessions"
    `), "drawer closed with trigger focus restored");
    await command("Emulation.setDeviceMetricsOverride", {width:1440, height:1040, deviceScaleFactor:1, mobile:false});
    await type("message", "Route returns to the returns queue and preserve the other routes.");
    await click("send");
    await contains("proof-title", "Product check passed");
    await click("inspect");
    await contains("proof-evidence", "Other routes preserved");
    await click("approve");
    await click("confirm");
    await contains("proof-title", "Result approved");
    assert.equal(await evaluate('localStorage.getItem("factory-token")'), null);
    await command("Target.closeTarget", {targetId:tab}, false);
    await openTab();
    assert.equal(await visible("navigation"), false);
    process.stdout.write("reconnect\n");
    const second = JSON.parse((await input.next()).value);
    assert.equal(second.address, first.address);
    await pair(second.code);
    await until(() => evaluate('Boolean(document.querySelector(".session-row"))'), "saved session");
    await evaluate('document.querySelector(".session-row").click()');
    await contains("proof-title", "Result approved");
    assert.deepEqual(external, []);
    assert.deepEqual(faults, []);
    process.stdout.write("passed\n");
} finally {
    channel.close();
    process.stdin.pause();
    browser.kill();
}
