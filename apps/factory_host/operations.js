const storageKey = "factory-operation-v1";
const terminal = new Set(["succeeded", "failed", "outcome_unknown", "not_admitted"]);

export class Operations {
    constructor(storage, api) {
        this.storage = storage;
        this.api = api;
        this.marker = JSON.parse(storage.getItem(storageKey));
        this.envelope = null;
        this.result = null;
    }

    async start(draft) {
        if (this.marker) throw new Error("previous_operation_unresolved");
        if (typeof draft.installation !== "string" || !draft.installation) throw new Error("installation_required");
        const id = crypto.randomUUID();
        const expires_at = Date.now() + 30000;
        const marker = {id, installation: draft.installation, expires_at};
        const envelope = JSON.stringify({...draft, ...marker});
        this.storage.setItem(storageKey, JSON.stringify(marker));
        this.envelope = envelope;
        this.marker = marker;
        try {
            return await this.retry();
        } catch (error) {
            // An explicit refusal on the initial POST is different from a failed lookup or replay.
            const denied = error.status === 403 && error.message === "conversation_denied";
            const staleNote = draft.action === "oss_hint" && draft.args?.draft &&
                error.status === 409 && error.message === "draft_changed";
            if ((denied || staleNote) && this.marker === marker && !this.result) {
                this.storage.removeItem(storageKey);
                this.marker = this.envelope = null;
                error.refusedBeforeAdmission = true;
            }
            throw error;
        }
    }

    accept(result) {
        if (!this.marker || result.id !== this.marker.id || result.installation !== this.marker.installation ||
            result.expires_at !== this.marker.expires_at) throw new Error("operation_binding_mismatch");
        if (!terminal.has(this.result?.status)) this.result = result;
        return this.result;
    }

    async retry() {
        if (!this.marker || !this.envelope || terminal.has(this.result?.status)) throw new Error("original_request_unavailable");
        return this.accept(await this.api("commands", JSON.parse(this.envelope)));
    }

    async observe() {
        if (!this.marker) return null;
        if (terminal.has(this.result?.status)) return this.result;
        try {
            return this.accept(await this.api("commands/" + encodeURIComponent(this.marker.id)));
        } catch (error) {
            if (error.status === 404 && error.message === "unknown_command") return null;
            throw error;
        }
    }

    async closeExpired() {
        if (!this.marker) throw new Error("no_tracked_operation");
        const {id, installation, expires_at} = this.marker;
        return this.accept(await this.api("commands/" + encodeURIComponent(id) + "/close", {installation, expires_at}));
    }

    acknowledge() {
        if (!terminal.has(this.result?.status)) throw new Error("previous_operation_unresolved");
        this.storage.removeItem(storageKey);
        this.marker = this.envelope = this.result = null;
    }
}
