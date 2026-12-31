const states = {
    idle:"Ready", ready_local:"Verified locally", queued:"Ready to run", running:"In progress", stopping:"Stopping",
    rejected:"Needs attention", failed:"Failed", paused:"Paused", stopped:"Stopped", stale:"Last seen",
    observed:"Pass ended", scheduled:"Scheduled", started:"Pass started", outcome_unknown:"Outcome unknown",
    unavailable:"Unavailable", delivered:"Delivered", expired:"Expired", discarded:"Discarded",
    confirmation_required:"Confirm the change before continuing.",
    oss_operation_blocked:"The controller could not complete this request. Check the latest state before retrying.",
    oss_scope_denied:"Choose a project registered for this workspace.",
    oss_guarded_runner_required:"Ask the host owner to register an approved guarded runner.",
    oss_registration_in_use:"This registration already belongs to an attached workspace.",
    oss_registration_required:"Ask the host owner to register an OSS workspace.",
    oss_runner_busy:"Wait for this pass to end before changing the executor.",
    oss_routes_changed:"Executor settings have changed. Refresh before confirming.",
    oss_selection_changed:"Selection settings have changed. Refresh before confirming.",
    rights_stale_decision:"The permission decision has changed. Refresh before confirming.",
    hint_unavailable:"The attempt is no longer accepting notes.",
    hint_pending:"A note is already waiting for this attempt.",
};
export const ossText = (value) => states[value] || (value ? String(value).replaceAll("_"," ") : "Unknown");
const number = new Intl.NumberFormat("en");
const n = (value) => value == null ? "Unknown" : number.format(value);
const units = (value, unit) => value == null ? "Unknown" : n(value) + " " + unit;
const issueRef = (task) => task.repo + " #" + task.number;
const exercise = {
    repo:"example/repo", number:10, title:"Parser returns the wrong number",
    description:"The example issue reports 45 for input 9 and expects 63.",
    issue:"https://github.com/example/repo/issues/10", priority:40,
};
const isExercise = (sample, task) => sample && task?.repo===exercise.repo && task.number===exercise.number;
const rightNames = {open:"open a pull request", update:"update an existing pull request"};
const sentence = (text) => text.charAt(0).toUpperCase()+text.slice(1);
const roles = {main:"Triage and specification", implement:"Implementation", review:"Independent review"};
const executors = {"fixture-main":"Demo analyst", "fixture-main-alt":"Demo analyst (alternate)",
    "fixture-builder":"Demo implementer", "fixture-reviewer":"Demo reviewer"};
const runnerName = (id) => executors[id] || id || "Unconfirmed";
const lateNote = "This stage ended before the note could be queued.";
const savedLateNote = lateNote + " The private draft is still available.";
const reads = new Set(["oss_status","oss_activity","oss_task","oss_handoff","oss_results","oss_rights_status"]);
export const isOSSRead = (action) => reads.has(action);

export function createOSSSetup({el, available, dispatch, choose, factoryName}) {
    return (root, ready, parent) => {
        const descriptor = ready.oss;
        const group = el("section", undefined, "oss-setup");
        group.append(el("h2","Connect an OSS workspace"),
            el("p","Choose a registration prepared by the host owner. Connecting loads its queue and settings without starting a pass."));
        if (!descriptor.available) group.append(el("p",ossText(descriptor.reason),"muted"));
        else {
            const inUse = new Set(ready.installations.filter(row=>row.adapter===descriptor.id).map(row=>row.registration));
            const select = el("select");
            select.id = "oss-registration";
            select.append(...descriptor.registrations.filter(row=>!inUse.has(row.id))
                .map(row=>new Option(row.id + " · " + row.projects.join(", "),row.id)));
            const label=el("label","Registered workspace");
            label.htmlFor=select.id;
            const button=el("button","Connect workspace","primary");
            button.id="oss-connect";
            button.type="button";
            button.disabled=!select.options.length || !available("wizard_install_ready",parent);
            button.onclick=()=>dispatch("wizard_install_ready",{adapter:descriptor.id,catalog:descriptor.catalog,registration:select.value},parent);
            if(select.options.length) group.append(label,select,button);
            else group.append(el("p","Every available registration is already connected.","muted"));
            for(const row of ready.installations.filter(row=>row.adapter===descriptor.id && row.status==="active" && !row.error)){
                const open=el("button","Open " + factoryName(row.id));
                open.type="button";
                open.onclick=()=>choose(row.id);
                group.append(open);
            }
        }
        root.append(group);
    };
}

export function createOSS({root, picker, mode, el, icon, available, observe, send, confirm, rerender, privateDraft, addressStorage}) {
    const workspaces=new Map();
    let shown=null, serial=0, lastStamp="";
    document.addEventListener("visibilitychange",()=>{
        if(!document.hidden && shown){workspace(shown).updated=0;rerender();}
    });
    const addressKey="switchyard-oss-hint-addresses";
    const drafts=new Map();
    let remembered={};
    try { remembered=JSON.parse(addressStorage.getItem(addressKey) || "{}"); } catch {}
    function remember(path, sent=false) {
        remembered[path]=sent;
        for(const key of Object.keys(remembered).slice(0,-48)) delete remembered[key];
        addressStorage.setItem(addressKey,JSON.stringify(remembered));
    }
    function hintAddress(factory,agent) {
        if(!agent?.target?.attempt_id || !agent.phase || !agent.target.id) return "";
        return sentNotePath(factory.id,{...agent.target,phase:agent.phase});
    }
    function sentNotePath(installation,{id,attempt_id,phase}) {
        return [installation,id,attempt_id,phase].map(encodeURIComponent).join("/");
    }
    function noteStatus(draft) {
        if(draft.busy==="read") return "Loading saved note…";
        if(draft.busy) return "Saving note…";
        if(draft.error) return draft.error;
        if(draft.sent) return "Check the note receipt below.";
        if(draft.value!==draft.saved) return "Changes not saved yet.";
        return draft.saved ? "Draft saved privately." : "Advice goes to this attempt.";
    }
    function draftError(error) {
        if(error.message==="draft_changed") return "The saved note changed elsewhere. Load the saved version before editing or discarding.";
        if(error.message==="stale_address") return "This stage ended before the note could be saved. Your text is still in this tab.";
        if(error.message==="conversation_denied") return "This workspace did not allow the note request. Check your access and try again.";
        return "The note could not be confirmed. Keep this tab open and load the saved version before retrying.";
    }
    function notifyDraft(draft) {
        if(drafts.get(draft.path)!==draft) return;
        const panel=root.querySelector('[data-note-address]');
        if(panel?.dataset.noteAddress===draft.path) {
            panel.querySelector("[role=status]").textContent=noteStatus(draft);
            const blocked=draft.busy || draft.revision===null || draft.error || draft.sent;
            panel.querySelector("#oss-hint-text").disabled=draft.revision===null || draft.sent;
            panel.querySelector("#oss-hint-send").disabled=Boolean(blocked || !draft.sendable || !draft.value.trim());
            panel.querySelector("#oss-draft-reload").hidden=!draft.error;
            panel.querySelector("#oss-draft-discard").disabled=Boolean(draft.busy || draft.revision===null ||
                (!draft.saved && !draft.value) || draft.error);
        }
        rerender();
    }
    async function loadDraft(draft, replace=false) {
        if(draft.busy) return;
        draft.busy="read";
        notifyDraft(draft);
        try {
            const row=await privateDraft(draft.path);
            if(drafts.get(draft.path)!==draft) return;
            if(!replace && draft.value!==draft.saved && draft.value!==(row.text || "")) {
                draft.error="The saved note could not be reconciled. Loading it replaces the unsaved text in this tab.";
                return;
            }
            draft.saved=draft.value=row.text || "";
            draft.revision=row.revision;draft.sendable=row.sendable;draft.error="";
            const input=root.querySelector("[data-note-address] #oss-hint-text");
            if(input?.closest("[data-note-address]").dataset.noteAddress===draft.path && input.value!==draft.value)
                input.value=draft.value;
        } catch(error) {
            draft.error=draftError(error);
        } finally {
            draft.busy="";
            notifyDraft(draft);
        }
    }
    function noteFor(path) {
        if(!drafts.has(path)) {
            const draft={path, revision:null, value:"", saved:"", busy:"read", sendable:false, error:"",
                sent:remembered[path]===true, timer:null};
            drafts.set(path,draft);
            queueMicrotask(()=>{draft.busy="";void loadDraft(draft);});
        }
        return drafts.get(path);
    }
    async function writeDraft(draft, discard=false) {
        clearTimeout(draft.timer);
        if(draft.busy || draft.revision===null || draft.error || (!discard && (draft.sent || draft.value===draft.saved)))
            return;
        const value=draft.value;
        draft.busy=discard?"discard":"write";
        notifyDraft(draft);
        try {
            const row=await privateDraft(draft.path,discard?{revision:draft.revision}:{revision:draft.revision,text:value},
                discard?"DELETE":"PUT");
            if(drafts.get(draft.path)!==draft) return;
            draft.saved=row.text || "";
            draft.revision=row.revision;draft.sendable=row.sendable;
            if(discard && draft.value===value){
                draft.value="";
                draft.sent=false;
                remember(draft.path);
                const input=root.querySelector("[data-note-address] #oss-hint-text");
                if(input?.closest("[data-note-address]").dataset.noteAddress===draft.path) input.value="";
            }
        } catch(error) {
            draft.error=draftError(error);
        } finally {
            draft.busy="";
            notifyDraft(draft);
        }
        if(!draft.error && !draft.sent && draft.value!==draft.saved) await writeDraft(draft);
    }
    window.addEventListener("beforeunload",event=>{
        if([...drafts.values()].some(draft=>draft.value!==draft.saved && !draft.sent)){
            event.preventDefault();
            event.returnValue="";
        }
    });
    function noteForm(factory,model,running,path) {
        const draft=noteFor(path);
        const hint=el("form",undefined,"oss-hint");
        hint.dataset.noteAddress=path;
        const label=el("label","Note for "+ossText(running.phase));label.htmlFor="oss-hint-text";
        const input=el("textarea");input.id="oss-hint-text";input.maxLength=500;input.required=true;
        input.value=draft.sent?"":draft.value;input.disabled=draft.revision===null || draft.sent;
        input.setAttribute("aria-describedby","oss-draft-status");
        input.oninput=()=>{
            draft.value=input.value;remember(path);
            clearTimeout(draft.timer);
            draft.timer=setTimeout(()=>void writeDraft(draft),450);
            notifyDraft(draft);
        };
        const status=el("p",noteStatus(draft),"fine muted");status.id="oss-draft-status";status.setAttribute("role","status");
        const buttons=el("div",undefined,"buttons oss-note-actions");
        const add=el("button","Queue note","primary");add.type="submit";add.id="oss-hint-send";
        add.disabled=Boolean(draft.busy || draft.error || draft.sent || !draft.sendable || !draft.value.trim());
        const reload=button("oss-draft-reload","Load saved note",()=>void loadDraft(draft,true));
        reload.hidden=!draft.error;
        const discard=button("oss-draft-discard","Discard draft",()=>void writeDraft(draft,true),
            !draft.busy && !draft.error && (draft.saved || draft.value) && draft.revision!==null);
        discard.classList.add("ghost");
        buttons.append(add,discard,reload);
        hint.append(label,input,status,buttons);
        hint.onsubmit=async(event)=>{
            event.preventDefault();
            if(!available("oss_hint",factory) || !draft.value.trim() || draft.error || draft.sent || draft.busy ||
                !model.activity?.agents.some(agent=>agent.target?.can_hint && hintAddress(factory,agent)===path)) return;
            await writeDraft(draft);
            if(draft.error || !draft.sendable || draft.value!==draft.saved || !available("oss_hint",factory)) return;
            if(drafts.get(path)!==draft || draft.sent || draft.revision===null ||
                !model.activity?.agents.some(agent=>agent.target?.can_hint && hintAddress(factory,agent)===path)) return;
            const args={id:running.target.id,attempt_id:running.target.attempt_id,
                draft:{phase:running.phase,revision:draft.revision}};
            draft.sent=true;remember(path,true);
            notifyDraft(draft);
            if(await send("oss_hint",args,factory)===false) {
                draft.sent=false;remember(path);
                notifyDraft(draft);
            }
        };
        return hint;
    }
    function earlierNotes(panel,factory,item,current,endedNote) {
        let endedDraft;
        const prefix=[factory.id,item.id].map(encodeURIComponent).join("/")+"/";
        for(const path of Object.keys(remembered).filter(path=>path.startsWith(prefix) && path!==current).slice(-8)) {
            const draft=noteFor(path);
            if(!draft.saved && !draft.value && !draft.error) continue;
            const phase=decodeURIComponent(path.split("/").at(-1));
            const id=path.replaceAll("/","-");
            const earlier=disclosure("Private draft · "+ossText(phase),"oss-old-note-"+id);
            const source=draft.value!==draft.saved ? "Unsaved text from this tab." : "Saved for this stage.";
            earlier.append(el("p",source,"fine muted"));
            if(draft.value) earlier.append(el("p",draft.value,"oss-note-text"));
            if(draft.error || !draft.saved) earlier.append(el("p",noteStatus(draft),"fine muted"));
            if(draft.error) earlier.append(button("oss-old-load-"+id,"Load saved note",()=>void loadDraft(draft,true)));
            else earlier.append(button("oss-old-discard-"+id,"Discard saved text",()=>void writeDraft(draft,true),
                draft.revision!==null && !draft.busy));
            panel.append(earlier);
            if(path===endedNote && draft.error===savedLateNote) endedDraft=earlier;
        }
        return endedDraft;
    }
    function workspace(id) {
        if(!workspaces.has(id)) {
            const path=Object.keys(remembered).findLast(key=>key.startsWith(encodeURIComponent(id)+"/"));
            const focus=path ? decodeURIComponent(path.split("/")[1]) : "";
            workspaces.set(id,{tab:"queue",focus,expanded:Boolean(focus),known:new Map(),events:new Map(),
                updated:0,packets:new Map(),open:new Set()});
        }
        return workspaces.get(id);
    }
    async function read(factory, action, args={}) {
        const result=await observe(factory,action,args);
        if(result?.status!=="succeeded") throw Error(result?.error || result?.status || "unavailable");
        return result.result;
    }
    async function refresh(factory, model, urgent=false) {
        const active=model.activity?.agents.some(agent=>["running","stopping"].includes(agent.state)) ||
            [...model.events.values()].some(event=>["scheduled","started"].includes(event.state));
        if(document.hidden || model.loading || shown!==factory.id ||
                (!urgent && Date.now()-model.updated<(active?1400:7000))) return;
        model.updated=Date.now();
        model.loading=true;
        const generation=serial;
        const reads = [read(factory,"oss_status"),read(factory,"oss_activity")];
        const task=model.focus || model.known.keys().next().value;
        if(task && model.tab==="queue" && (urgent || model.detail?.task?.id!==task ||
                ["running","queued"].includes(model.detail?.task?.status))) reads.push(read(factory,"oss_task",{task}));
        try {
            const [status,activity,detail]=await Promise.allSettled(reads);
            if(serial!==generation || shown!==factory.id) return;
            if(status.status==="fulfilled"){
                model.status=status.value;
                for(const item of status.value.factory.queue || []) if(item.id) model.known.set(item.id,item);
                model.lastStatus=Date.now();
            }
            if(activity.status==="fulfilled") model.activity=activity.value;
            else model.activity=null;
            if(detail?.status==="rejected" && (model.focus || model.known.keys().next().value)===task) {
                model.detailError=ossText(detail.reason.message);
            }
            if(detail?.status==="fulfilled" && (model.focus || model.known.keys().next().value)===task) {
                model.detailError="";
                model.detail=detail.value;
                if(detail.value.task?.id===task) model.known.set(task,detail.value.task);
            }
            model.error=status.status==="rejected"?ossText(status.reason.message):"";
        } finally {
            model.loading=false;
            if(serial===generation && shown===factory.id) rerender();
        }
    }
    function button(id,label,handler,enabled=true,primary=false) {
        const node=el("button",label,primary?"primary":undefined);
        node.id=id; node.type="button"; node.disabled=!enabled; node.onclick=handler;
        return node;
    }
    function control(id,label,type,value,choices) {
        const wrap=el("div",undefined,"oss-field");
        const caption=el("label",label); caption.htmlFor=id;
        const input=el(choices?"select":"input");
        input.id=id;
        if(choices) input.append(...choices.map(([key,name])=>new Option(name,key)));
        else input.type=type;
        input.value=value ?? "";
        wrap.append(caption,input);
        return [wrap,input];
    }
    function facts(rows) {
        const data=el("dl",undefined,"oss-facts");
        for(const [label,value] of rows)data.append(el("dt",label),el("dd",value));
        return data;
    }
    function disclosure(title, id) {
        const details=el("details",undefined,"disclosure oss-disclosure");
        details.id=id;
        const summary=el("summary",title); summary.id=id+"-summary";
        details.append(summary);
        return details;
    }
    function command(factory,action,id,label,args,{copy,danger=false,primary=false,enabled=true,details}={}) {
        return button(id,label,()=>copy ?
            confirm(factory,action,args,{title:label+"?",copy,danger,details,trigger:id}) : send(action,args,factory),
        enabled && available(action,factory),primary);
    }
    function selectTab(factory,model,tab) {
        model.tab=tab;
        model.resetDisclosure=true;model.open.clear();lastStamp="";
        rerender();
        if(tab==="results" || tab==="access"){
            const action=tab==="results"?"oss_results":"oss_rights_status";
            model[tab]=null;
            model.sectionError="";
            void read(factory,action).then(value=>{model[tab]=value;}).catch(error=>{
                model.sectionError=ossText(error.message);
            }).finally(rerender);
        }
    }
    function form(title, fields, submit, reviewLabel) {
        const section=el("form",undefined,"oss-sheet");
        section.append(el("h3",title),...fields);
        const save=el("button",reviewLabel || "Add to queue");
        save.type="submit";
        const firstInput=fields[0]?.querySelector("input,select,textarea");
        if(firstInput) save.id=firstInput.id+"-save";
        section.append(save);
        section.onsubmit=(event)=>{event.preventDefault();submit();};
        return section;
    }
    function selectionForm(factory,model,selection) {
        const saved=selection.settings;
        const draft=model.selectionDraft ||= {
            revision:selection.revision, names:{...saved.languages},
            preferred:{...saved.preferred_projects}, stars:saved.min_stars,
        };
        const list=el("div",undefined,"oss-language-list");
        const [stars,star]=control("oss-stars","Minimum stars","number",draft.stars);
        star.min=1;star.max=1000000;
        star.oninput=()=>{draft.stars=star.value;};
        const fields=new Map();
        const group=el("fieldset",undefined,"oss-filter-group");
        group.append(el("legend","Languages"),list);
        const add=button("oss-language-add","Add language",()=>{
            let index=1;
            while(Object.hasOwn(draft.names,"language"+index) || Object.hasOwn(saved.languages,"language"+index)) index++;
            const key="language"+index;
            draft.names[key]="";
            lastStamp="";rerender();
            document.getElementById("oss-language-"+key)?.focus();
        },Object.keys(draft.names).length<16);
        group.append(add);
        for(const [key,value] of Object.entries(draft.names)){
            const row=el("div",undefined,"oss-language-row");
            const [field,input]=control("oss-language-"+key,"Language name","text",value);
            const error=el("p",undefined,"fine danger");
            error.id=input.id+"-error"; error.setAttribute("role","status");
            input.setAttribute("aria-describedby",error.id);
            input.maxLength=48;
            input.oninput=()=>{
                draft.names[key]=input.value;error.textContent="";
                input.removeAttribute("aria-invalid");
                for(const preferred of projectInputs.values()){
                    const option=[...preferred.options].find(row=>row.value===key);
                    if(option) option.textContent=input.value.trim() || "Unnamed language";
                }
            };
            fields.set(key,{input,error});
            const remove=button("oss-language-remove-"+key,"Remove",()=>{
                delete draft.names[key];lastStamp="";rerender();
                document.getElementById("oss-language-add")?.focus();
            },Object.keys(draft.names).length>1);
            remove.setAttribute("aria-label","Remove "+(value || "this language"));
            field.append(error);row.append(field,remove);list.append(row);
        }
        const projects=disclosure("Project language preferences","oss-preferred");
        const projectError=el("p",undefined,"fine danger");
        projectError.id="oss-preferred-error";projectError.setAttribute("role","status");
        const projectInputs=new Map();
        for(const [index,project] of factory.projects.entries()){
            const values=[["","No preference"],...Object.entries(draft.names).map(([key,name])=>[key,name.trim() || "Unnamed language"])];
            const preferred=draft.preferred[project];
            if(preferred && !Object.hasOwn(draft.names,preferred)) values.push([preferred,"Selected language was removed"]);
            const [field,input]=control("oss-preferred-"+index,project,"text",preferred,values);
            input.setAttribute("aria-describedby",projectError.id);
            input.disabled=Boolean(saved.stdlib_projects?.[project]);
            input.onchange=()=>{draft.preferred[project]=input.value;projectError.textContent="";input.removeAttribute("aria-invalid");};
            projectInputs.set(project,input);
            projects.append(field);
        }
        projects.append(projectError);
        const starsError=el("p",undefined,"fine danger");
        starsError.id="oss-stars-error";starsError.setAttribute("role","status");
        star.setAttribute("aria-describedby",starsError.id);
        star.oninvalid=()=>{starsError.textContent="Enter a whole number from 1 to 1,000,000.";};
        stars.append(starsError);
        const section=form("Search and selection",[group,stars,projects],()=>{
            const known=new Set();
            const languages=Object.fromEntries(Object.entries(draft.names).map(([key,value])=>[key,value.trim()]));
            const preferred=Object.fromEntries(Object.entries(draft.preferred).filter(([,key])=>key));
            let invalid;
            for(const [key,{input,error}] of fields){
                const name=languages[key], folded=name.toLowerCase();
                const valid=/^[\p{L}\p{N}_+#.*'()/&@-]+(?: [\p{L}\p{N}_+#.*'()/&@-]+)*$/u.test(name);
                const pinned=Object.keys(saved.stdlib_projects || {}).some(project=>saved.preferred_projects[project]===key);
                const message=!valid?"Enter one language name, such as JavaScript.":
                    known.has(folded)?"Use a different name for each language.":
                    pinned && name!==saved.languages[key]?"This name is fixed by a registered project.":"";
                error.textContent=message;
                if(message) input.setAttribute("aria-invalid","true");
                else input.removeAttribute("aria-invalid");
                if(message) invalid ||= input;
                known.add(folded);
            }
            for(const [project,key] of Object.entries(preferred)){
                const input=projectInputs.get(project);
                const error=!Object.hasOwn(languages,key);
                if(error) input?.setAttribute("aria-invalid","true");
                else input?.removeAttribute("aria-invalid");
                if(error){
                    projectError.textContent="Choose a current language or remove the preference for "+project+".";
                    projects.open=true;invalid ||= input;
                }
            }
            if(saved.repository_only.some(key=>!Object.values(preferred).includes(key))){
                projectError.textContent="Keep a project preference for each language limited to named repositories.";
                projects.open=true;
                invalid ||= projects.querySelector("summary");
            }
            if(invalid) { invalid.focus();return; }
            const values={...saved,languages,preferred_projects:preferred,min_stars:star.valueAsNumber};
            confirm(factory,"oss_selection",{expected_revision:draft.revision,confirmed:true,settings:values},
                {title:"Save search filters?",copy:"Future searches in this workspace use these values.",trigger:"oss-language-save",
                    content:()=>{
                        const rows=[
                            ["Languages",Object.values(languages).join(", ")],["Minimum stars",n(values.min_stars)],
                            ...Object.entries(preferred).map(([project,key])=>[project,languages[key]]),
                        ];
                        if(!Object.keys(preferred).length) rows.push(["Project preferences","None"]);
                        const summary=el("div",undefined,"oss-consent");
                        summary.append(facts(rows));
                        return summary;
                    },
                });
        }, "Review filters");
        section.querySelector('button[type="submit"]').id="oss-language-save";
        return section;
    }
    function settings(factory,model) {
        const status=model.status, area=el("div",undefined,"oss-settings-grid");
        if(!status) return el("p","Waiting for the saved settings.","muted");
        const [threshold,quota]=control("oss-quota","Capacity remaining (%)","number",model.quotaDraft ?? status.limits.quota_stop);
        quota.oninput=()=>{model.quotaDraft=quota.value;};
        quota.required=true; quota.min=1; quota.max=100;
        if(available("oss_limits",factory)) area.append(form("Quota stop",[threshold],()=>confirm(factory,"oss_limits",
            {quota_stop:quota.valueAsNumber,expected_limits_revision:status.factory.control.limits_revision,confirmed:true},
            {title:"Change quota threshold?",copy:"New passes will stop at "+quota.valueAsNumber+"% remaining. The current threshold is "+status.limits.quota_stop+"%.",
                trigger:"oss-quota-save"}), "Review quota threshold"));
        else area.append(facts([["Quota stop threshold",n(status.limits.quota_stop)+"% remaining"]]));
        const spec=status.executors;
        const routeInputs=Object.keys(roles).filter(role=>spec.allowed[role]).map(role=>{
            const choices=spec.allowed[role];
            const [field,input]=control("oss-route-"+role,roles[role],"text",
                model.routeDraft?.[role] ?? spec.selected[role],choices.map(id=>[id,runnerName(id)]));
            input.onchange=()=>{model.routeDraft={...model.routeDraft,[role]:input.value};};
            return [role,field,input];
        });
        if(routeInputs.length && available("oss_routes",factory)){
            const block=form("Executors for the next pass",routeInputs.map(([,field])=>field),()=>confirm(factory,"oss_routes",
                {expected_revision:spec.revision,selected:Object.fromEntries(routeInputs.map(([role,,input])=>[role,input.value])),confirmed:true},
                {title:"Save executors?",copy:"These choices apply to the next pass. The controller refuses changes during an active pass.",
                    details:routeInputs.map(([role,,input])=>roles[role]+" · "+runnerName(input.value)),trigger:"oss-route-main-save"}), "Review executors");
            block.insertBefore(el("p","Applies to the next pass.","fine muted"),block.children[1]);
            area.append(block);
        } else area.append(el("p",routeInputs.length?"Executor settings are temporarily unavailable.":"A guarded runner must be registered on the host.","muted"));
        const selection=status.selection;
        if(selection?.settings && available("oss_selection",factory)) area.append(selectionForm(factory,model,selection));
        if(available("oss_experience",factory)){
            const [label,input]=control("oss-experience","Experience for this workspace","text","on",
                [["on","Use experience"],["off","Turn off experience"],["clear","Clear saved experience"]]);
            const pane=form("Experience",[label],()=>confirm(factory,"oss_experience",{mode:input.value,confirmed:true},
                {title:"Change experience settings?",copy:input.selectedOptions[0].textContent+" for this workspace.",trigger:"oss-experience-save"}), "Review experience settings");
            if(status.experience) pane.insertBefore(el("p","Saved state · "+ossText(status.experience.enabled===true?"enabled":
                status.experience.enabled===false?"disabled":status.experience.mode),"fine muted"),pane.children[1]);
            area.append(pane);
        }
        const saved=disclosure("Registered stage models and executor revision","oss-stage-models");
        saved.append(facts([
            ...Object.entries(status.routes || {}).map(([stage,route])=>[ossText(stage),route.model || "Unconfirmed"]),
            ["Executor revision",spec.revision],
        ]));
        const controls=el("section",undefined,"oss-sheet oss-controls");
        controls.append(el("h3","Factory admission"),el("p","Pausing or stopping closes admission. A call already in progress may finish.","muted"),
            command(factory,factory.control.paused?"oss_resume":"oss_pause","oss-pause",
                factory.control.paused?"Resume admission":"Pause admission",{confirmed:true},
                {copy:"This changes admission for the whole workspace. Resuming starts no work."}),
            command(factory,"oss_stop","oss-stop","Stop admission",{confirmed:true},
                {copy:"Stop admitting work and clear pending requests. An active call may still finish.",danger:true}),saved);
        area.append(controls);
        return area;
    }
    function report(model) {
        if(!model.results) return el("p",model.sectionError || "Loading the 28-day report…","oss-wait muted");
        const info=model.results, cost=info.costs?.window_activity || {}, t=cost.tokens || {}, owner=cost.owner || {};
        const area=el("section",undefined,"oss-report");
        const attempts=cost.attempts == null ? "Attempt count unavailable" :
            n(cost.attempts)+(cost.attempts===1?" attempt":" attempts");
        const measured=t.measured == null ? "measured usage unavailable" : units(t.measured,"tokens measured");
        area.append(el("h2",attempts+" · "+measured),
            el("p",info.limited || cost.limited ? "The report covers part of the available records." :
                "Activity recorded in the last 28 days. Local packages do not count as external results.","muted"));
        const columns=el("div",undefined,"oss-report-grid");
        for(const [title,rows] of [
            ["Token accounting", [["Measured",units(t.measured,"tokens")],["Unmeasured charge",units(t.unmeasured,"tokens")],
                ["Total accounted",units(t.charged,"tokens")],["Reserved",units(t.reserved,"tokens")]]],
            ["Owner time", [["Time recorded",owner.known_minutes == null ? "Unavailable" : units(owner.known_minutes,"min")],["Full time records",n(owner.complete)],
                ["Partial time records",n(owner.partial)],["Missing time records",n(owner.missing)]]],
            ["External results", [["Accepted",n(info.accepted)],["Assessed",n(info.assessed)]]],
        ]){
            const group=el("section",undefined,"oss-report-group");
            group.append(el("h3",title),facts(rows));
            columns.append(group);
        }
        area.append(columns,el("p","The accounted total includes reservations retained when measurement is incomplete.","fine muted"));
        return area;
    }
    function access(factory,model) {
        const area=el("section",undefined,"oss-permissions");
        area.append(el("h2","Repository permissions"),
            el("p","These owner decisions apply only if a trusted publishing connection is added. External publication is unavailable here.","muted"));
        const rights=model.access?.repositories || [];
        if(!rights.length){
            area.append(el("p",model.sectionError || (model.access?"Complete a local package to establish its policy binding.":"Loading repository permissions…"),"muted"));
            return area;
        }
        if(factory.projects.length!==1 || rights.length!==1){
            area.append(el("p","Ask the host owner for an exact project-to-repository binding before recording a decision.","muted"));
            return area;
        }
        const [row]=rights,[project]=factory.projects;
        const identity=[["Repository",project+" · ID "+row.repo_id],["Owner account","ID "+row.owner_id]];
        const policy=disclosure("Policy and decision revision","oss-policy");
        policy.append(facts([["Policy fingerprint",row.policy],["Decision revision",row.revision]]));
        area.append(facts([...identity,["Decision",ossText(row.decision)],
            ["Allowed actions",sentence(row.actions.map(value=>rightNames[value] || ossText(value)).join(", ")) || "None"],
            ["Autonomous",row.autonomous?"Yes":"No"]]),policy);
        const actions=el("div",undefined,"buttons oss-permission-actions");
        for(const [id,label,requested,approval] of [
            ["oss-right-open","Allow opening",["open"],"Allow opening"],
            ["oss-right-update","Allow opening and updates",["open","update"],"Allow opening and updates"],
            ["oss-right-revoke","Revoke permission",[],"Revoke permission"],
        ]){
            actions.append(button(id,label,()=>confirm(factory,"oss_rights_decide",
                {project,owner_id:row.owner_id,repo_id:row.repo_id,policy:row.policy,expected_revision:row.revision,actions:requested,confirmed:true},
                {title:label+"?", copy:"This saves a policy decision. Publishing is unavailable here. No pass will start.",
                    danger:!requested.length, trigger:id, confirm:approval,
                    content:()=>{
                        const body=el("div",undefined,"oss-consent");
                        const binding=disclosure("Exact policy and revision","oss-consent-binding");
                        binding.append(facts([["Policy fingerprint",row.policy],["Decision revision",row.revision]]));
                        body.append(facts([
                            ["Permission",requested.length?sentence(requested.map(value=>rightNames[value]).join(" and ")):"Remove all repository permissions"],
                            ...identity,["Current decision",ossText(row.decision)],
                        ]),binding);
                        return body;
                    },
                }),available("oss_rights_decide",factory)));
        }
        area.append(actions);
        return area;
    }
    function proof(factory,model,item,attempt,verified) {
        const details=disclosure("Verification and receipt","oss-packet");
        const load=()=>{
            if(document.activeElement?.id==="oss-packet-retry") details.querySelector("summary").focus();
            const pending={loading:true};
            model.packets.set(item.id,pending);
            rerender();
            void read(factory,"oss_handoff",{task:item.id}).then(value=>{
                if(model.packets.get(item.id)===pending) model.packets.set(item.id,{value});
            }).catch(error=>{
                if(model.packets.get(item.id)===pending) model.packets.set(item.id,{error:ossText(error.message)});
            }).finally(rerender);
        };
        const state=model.packets.get(item.id);
        if(state?.loading) {
            const waiting=el("p","Loading the handoff receipt…","muted");
            waiting.setAttribute("role","status");
            details.append(waiting);
        } else if(state?.error) details.append(el("p",state.error,"muted"),button("oss-packet-retry","Retry receipt",load));
        if(attempt) details.append(facts([
            ["Verification",verified?"Passed":ossText(attempt.status)],
            ["Review decision",ossText(attempt.decision?.value)],
            ["Handoffs recorded",n(attempt.spent)],["Reserved",n(attempt.reserved)],
            ["Packet",attempt.packet_hash || "Unknown"],
            ["External receipt",verified && factory.mode==="synthetic_fixture" && !attempt.operation ?
                "Local package only" : ossText(attempt.operation?.outcome)],
        ]));
        else if(state?.value) details.append(el("p","There is no recorded handoff for this issue.","muted"));
        else if(!state) details.append(el("p","Loading the handoff receipt…","muted"));
        details.ontoggle=()=>{
            if(!details.isConnected) return;
            if(details.open && !model.packets.has(item.id)) load();
        };
        return details;
    }
    function latestWork(model,item) {
        return [...model.events.values()].findLast(event=>event.task===item.id);
    }
    function checkedPackage(item,event) {
        const result=event?.state==="observed" && event.result;
        if(!result || result.task?.id!==item.id || result.task.status!=="ready_local" ||
            item.attempts>result.task.attempts || !["ready_local","running"].includes(item.status)) return null;
        const attempt=result.handoff?.attempts?.at(-1);
        return approved(attempt) ? attempt : null;
    }
    function approved(attempt) {
        return attempt?.status==="approved" && Boolean(attempt.packet_hash) &&
            attempt.decision?.packet_hash===attempt.packet_hash;
    }
    function queue(factory,model,sample) {
        const status=model.status, activity=model.activity;
        const running=(activity?.agents || []).find(agent=>agent.state==="running" || agent.state==="stopping");
        const stopped=status?.factory.state==="stopped";
        const paused=stopped || factory.control.paused;
        const taskStatus=(row)=>row.status==="queued" && paused?"Queued · waiting for resume":ossText(row.status);
        const items=[...model.known.values()].sort((a,b)=>
            Number(b.id===running?.target?.id)-Number(a.id===running?.target?.id) ||
            Number(b.status==="running")-Number(a.status==="running") ||
            Number(b.status==="ready_local")-Number(a.status==="ready_local"));
        const item=model.known.get(model.focus) || (!model.focus && items[0]);
        const split=el("div",undefined,"oss-grid");
        const list=el("section",undefined,"oss-queue");
        list.append(el("h2","Queue"));
        if(!items.length) list.append(el("p",status?"No issues queued":"Loading the queue…","fine muted"));
        for(const row of items){
            const brief=isExercise(sample,row);
            const entry=button("oss-item-"+row.id,brief?exercise.title:issueRef(row),()=>{
                model.focus=row.id; model.detail=null; model.detailError=""; model.expanded=true;lastStamp="";
                model.resetDisclosure=true;model.open.clear();
                rerender(); void refresh(factory,model,true);
                document.getElementById("oss-task-heading")?.focus();
            });
            entry.className="oss-task-row";
            entry.setAttribute("aria-pressed",String(item?.id===row.id));
            const live=running?.target?.id===row.id || running?.assignment?.repo===row.repo && running?.assignment?.number===row.number;
            const checked=checkedPackage(row,latestWork(model,row));
            const meta=[brief?issueRef(row):"",checked ? "Local package approved" :
                row.status==="ready_local" ? "Checked package" :
                live && running.phase ? sentence(ossText(running.phase))+" in progress" : taskStatus(row)].filter(Boolean);
            if(meta.length) entry.append(el("span",meta.join(" · "),"fine muted"));
            list.append(entry);
        }
        const knownExercise=items.find(row=>isExercise(sample,row));
        if(available("oss_queue",factory)) {
            const issue=control("oss-issue","Issue address","url",model.issue || "");
            const priority=control("oss-priority","Priority","number",model.priority ?? 50);
            issue[1].required=true;
            priority[1].min=-100;priority[1].max=100;
            issue[1].oninput=()=>{model.issue=issue[1].value;}; priority[1].oninput=()=>{model.priority=priority[1].value;};
            const options=disclosure("Add by issue address","oss-add");
            const add=form("",[issue[0],priority[0]],()=>send("oss_queue",
                {issue:issue[1].value,priority:priority[1].valueAsNumber},factory));
            add.querySelector("h3").remove();
            add.querySelector("button").textContent="Add to queue";
            options.append(add);
            list.append(options);
        }
        if(available("oss_discover",factory) && factory.mode==="synthetic_fixture") {
            const search=command(factory,"oss_discover","oss-discover","Request search",{},{enabled:!factory.control.paused});
            search.classList.add("ghost");
            list.append(search);
        }
        if(model.search || status?.factory.last_discovery) {
            const observed=status?.factory.last_discovery;
            if(model.search) list.append(el("p","Search request · "+ossText(model.search.state),"fine muted"));
            if(observed) {
                const fields=Object.entries(observed).filter(([,value])=>["number","string"].includes(typeof value));
                const last=disclosure("Last search observation","oss-last-search");
                last.append(facts(fields.map(([name,value])=>[ossText(name),String(value)])));
                list.append(last);
            }
            if(factory.mode==="synthetic_fixture" && !factory.control.paused && specRevision(status)) {
                list.append(command(factory,"oss_pass","oss-pass","Run a search pass",{confirmed:true,executor_revision:specRevision(status)},
                    {enabled:!items.some(row=>row.status==="queued"),copy:"Run the saved search request if the queue is empty and the controller allows it."}));
            }
        }
        const panel=el("section",undefined,"oss-focus");
        split.dataset.detail=String(Boolean(item && model.expanded));
        split.dataset.empty=String(!item);
        if(item){
            const back=button("oss-back","Back to queue",()=>{
                model.expanded=false;lastStamp="";rerender();document.getElementById("oss-item-"+item.id)?.focus();
            });
            back.className="ghost";
            back.prepend(icon("back"));
            panel.append(back);
        }
        const brief=isExercise(sample,item);
        const heading=el("h2",item?(brief?exercise.title:issueRef(item)):sample?"Try a local repair":"Open an issue");
        heading.id="oss-task-heading";heading.tabIndex=-1;
        panel.append(heading);
        const sectionError=model.sectionError ? el("p",model.sectionError,"muted") : null;
        if(sectionError) panel.append(sectionError);
        if(!item){
            if(sample) {
                panel.classList.add("oss-first-task");
                panel.append(el("p",exercise.description+" Queue the issue to run the repair and its review locally.","muted"),
                    el("p",issueRef(exercise)+" · Local example","fine muted oss-context"));
                if(!knownExercise && available("oss_queue",factory)) panel.append(button("oss-load-example","Queue the example",
                    ()=>send("oss_queue",{issue:exercise.issue,priority:exercise.priority},factory),true,true));
            } else panel.append(el("p","Choose a queued issue or add one from a project in this workspace.","muted"));
            split.append(list,panel);
            return split;
        }
        panel.dataset.taskStatus=item.status;
        panel.dataset.taskId=item.id;
        const event=latestWork(model,item);
        const checked=checkedPackage(item,event);
        const terminal=event && !["scheduled","started"].includes(event.state);
        const active=!terminal && running && (running.target?.id===item.id ||
            running.assignment?.repo===item.repo && running.assignment?.number===item.number);
        const target=active && running.target?.id===item.id?running.target:null;
        const latest=model.detail?.task?.id===item.id?model.detail:null;
        const attempt=checked || model.packets.get(item.id)?.value?.attempts?.at(-1);
        const verified=Boolean(checked || !event && item.status==="ready_local" && approved(attempt));
        const context=el("p",brief?issueRef(item)+" · Local example":"", "fine muted oss-context");
        if(context.textContent) panel.append(context);
        if(paused && item.status!=="queued") panel.append(el("p",stopped?"Workspace stopped":"Admission paused","fine muted oss-paused-detail"));
        if(brief && !active) panel.append(el("p",exercise.description,"oss-brief muted"));
        if(verified) {
            const result=el("section",undefined,"oss-proof");
            const outcome=el("h3","Local package approved");
            outcome.prepend(icon("check"));
            result.append(outcome,el("p",factory.mode==="synthetic_fixture" ?
                "The check passed. This local exercise created no external pull request." : "The local check passed.","muted"));
            const selected=event?.result?.applied_executors || [];
            const author=selected.findLast(row=>row.stage==="implementation");
            const reviewer=selected.findLast(row=>row.stage==="review");
            if(author || reviewer) result.append(facts([
                ...(author?[["Implementation",runnerName(author.executor)]]:[]),
                ...(reviewer?[["Independent review",runnerName(reviewer.executor)]]:[]),
            ]));
            panel.append(result);
        } else if(active){
            const step=running.phase?ossText(running.phase):"Waiting for the next stage";
            const route=status?.routes?.[running.phase];
            const phase=el("section",undefined,"oss-phase");
            const next=el("h3",sentence(step));
            next.prepend(icon("agent"));
            phase.append(next);
            if(route) phase.append(el("p",runnerName(status.executors?.selected?.[route.role]),"oss-agent"));
            const activityLabel={starting:"Starting the stage",working:"Working on this issue",between_requests:"Between requests"}[running.turn_state];
            if(activityLabel) phase.append(el("p",activityLabel,"fine muted"));
            panel.append(phase);
        } else {
            panel.append(el("p",event && !terminal?ossText(event.state):taskStatus(item),"fine oss-task-state"));
            if(terminal && event.state!=="observed") panel.append(el("p",ossText(event.state)+
                (event.reason?" · "+ossText(event.reason):""),"fine muted"));
        }
        const receipts=new Map((activity?.hint_receipts || []).filter(row=>row.task_id===item.id)
            .map(row=>[row.request_id,row]));
        if(model.receipt?.task_id===item.id && !receipts.has(model.receipt.request_id)) receipts.set(model.receipt.request_id,model.receipt);
        const liveAddress=target ? hintAddress(factory,running) : "";
        if(event && !terminal && !target) receipts.clear();
        else if(target) {
            for(const [id,row] of receipts) if(row.attempt_id!==target.attempt_id) receipts.delete(id);
        }
        const observedSent=target && [...receipts.values()].some(row=>row.state==="queued" || row.stage===running.phase);
        const waitingForReceipt=liveAddress && remembered[liveAddress]===true;
        const showEditor=target?.can_hint && liveAddress && !waitingForReceipt && !observedSent;
        if(showEditor) panel.append(noteForm(factory,model,running,liveAddress));
        else if(active && !receipts.size) panel.append(el("p",waitingForReceipt ?
            "Waiting for the note receipt." : "This step is not accepting a note.","fine muted"));
        const endedNote=model.sectionError===lateNote ? model.endedNote : null;
        const endedDraft=earlierNotes(panel,factory,item,showEditor?liveAddress:"",endedNote);
        if(endedDraft){
            sectionError.hidden=model.open.has(endedDraft.id);
            endedDraft.ontoggle=()=>{sectionError.hidden=endedDraft.open;};
        } else if(showEditor && liveAddress===endedNote && drafts.get(liveAddress)?.error===savedLateNote) {
            sectionError.hidden=true;
        }
        for(const row of [...receipts.values()].sort((a,b)=>String(b.queued_at).localeCompare(String(a.queued_at)))) {
            const delivery=el("p","Note · "+ossText(row.state)+(row.stage?" · "+ossText(row.stage):"")+
                (row.reason?" · "+ossText(row.reason):""),"fine oss-delivery");
            delivery.prepend(icon(row.state==="delivered"?"check":"message"));
            panel.append(delivery);
        }
        if(item.status==="queued" && (!event || terminal) && !active) panel.append(command(factory,"oss_run","oss-run","Start local pass",
            {task:item.id,confirmed:true,routes_revision:status?.routes_revision,executor_revision:specRevision(status)},
            {enabled:factory.mode==="synthetic_fixture" && !paused && !running && !!status?.routes_revision,
                copy:"Start work on "+issueRef(item)+" with the saved executors. This pass stays local.",primary:true}));
        if(latest?.outcome?.label) panel.append(el("p",latest.outcome.label,"muted oss-outcome"));
        else if(latest?.reason) panel.append(el("p",latest.reason,"muted oss-outcome"));
        if(available("oss_handoff",factory)) panel.append(proof(factory,model,item,attempt,verified));
        if(available("oss_task",factory)) {
            const history=disclosure("Task history","oss-task-history");
            if(latest?.history?.length){
                const steps=el("ol",undefined,"oss-history");
                for(const row of latest.history) {
                    const step=el("li");
                    step.append(el("span",row.outcome?.label || ossText(row.state)+(row.reason?" · "+ossText(row.reason):"")));
                    if(row.at) step.append(el("time",row.at,"fine muted"));
                    steps.append(step);
                }
                history.append(steps);
            } else if(model.detailError) history.append(el("p",model.detailError,"muted"),
                button("oss-history-retry","Reload history",()=>void refresh(factory,model,true)));
            else history.append(el("p",latest?"No recorded stages yet.":"Loading task history…","muted"));
            panel.append(history);
        }
        for(const [i,draft] of (latest?.drafts || []).entries()) {
            if(typeof draft==="string" || typeof draft?.text==="string"){
                const privateDraft=disclosure("Private reply draft","oss-private-draft-"+i);
                privateDraft.append(el("p",typeof draft==="string"?draft:draft.text));panel.append(privateDraft);
            }
        }
        if(latest?.pr && !latest.drafts?.length && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/\d+$/.test(latest.pr)){
            const link=el("a","Open the original discussion to reply yourself");
            link.href=latest.pr;link.target="_blank";link.rel="noopener noreferrer";panel.append(link);
        }
        if(item.kind==="candidate" && item.status==="rejected" && status?.factory.state==="stopped" && latest?.calls===0 && !attempt) panel.append(command(factory,
            "oss_retry","oss-retry","Request retry",{id:item.id,confirmed:true},{copy:"Queue "+issueRef(item)+" for another attempt. This workspace stays stopped until you resume."}));
        split.append(list,panel);
        return split;
    }
    function specRevision(status){return status?.executors?.revision;}
    return {
        render(factory, sample){
            if(shown!==factory.id){shown=factory.id;lastStamp="";workspace(shown).resetDisclosure=true;}
            const model=workspace(factory.id);
            void refresh(factory,model);
            const stamp=JSON.stringify([factory,sample,model.tab,model.focus,model.expanded,model.status,
                (model.activity?.agents || []).map(({state,phase,turn_state,target,assignment})=>[state,phase,turn_state,target,assignment]),
                model.activity?.hint_receipts,model.detail,model.receipt,[...drafts.values()].map(d=>[d.path,d.revision,d.sent,d.busy,d.error,d.saved]),[...model.packets],[...model.events],model.results,model.access,
                model.error,model.sectionError,model.detailError,model.search,available("oss_run",factory),available("oss_status",factory)]);
            const focused=document.activeElement;
            const sameNote=focused.id!=="oss-hint-text" ||
                model.activity?.agents.some(agent=>agent.target?.can_hint &&
                    hintAddress(factory,agent)===focused.closest("[data-note-address]")?.dataset.noteAddress);
            if(stamp===lastStamp || lastStamp && sameNote && root.contains(focused) &&
                focused.matches("input, textarea, select"))return;
            lastStamp=stamp;
            const focus=root.contains(document.activeElement)?document.activeElement.id:"";
            if(!model.resetDisclosure){
                model.open=new Set([...root.querySelectorAll("details[open][id]")].map(row=>row.id));
            }
            model.resetDisclosure=false;
            picker.value=model.tab;
            picker.onchange=()=>selectTab(factory,model,picker.value);
            mode.textContent=(factory.mode==="synthetic_fixture"?"Local exercise":"Guarded runner required")+
                (model.status?.factory.state==="stopped"?" · Stopped":factory.control.paused?" · Admission paused":"");
            root.replaceChildren(model.tab==="settings"?settings(factory,model):
                model.tab==="results"?report(model):model.tab==="access"?access(factory,model):queue(factory,model,sample));
            if(model.error) {
                const diagnostic=disclosure("Refresh workspace","oss-refresh");
                diagnostic.append(el("p",model.error),button("oss-refresh-now","Refresh now",()=>void refresh(factory,model,true)));
                root.prepend(diagnostic);
            }
            for(const id of model.open) document.getElementById(id)?.setAttribute("open","");
            if(model.needsFocus && !document.activeElement?.closest("dialog")){
                const heading=document.getElementById("oss-task-heading");
                if(heading){
                    model.needsFocus=false;
                    heading.focus();
                }
            } else if(focus && !document.activeElement?.closest("dialog")) document.getElementById(focus)?.focus({preventScroll:true});
        },
        depart(){shown=null;},
        event(installation,event){
            const model=workspace(installation);
            model.events.set(event.id,event);model.updated=0;
            if(event.result?.task?.id){
                model.known.set(event.result.task.id,event.result.task);model.detail=null;
                model.packets.delete(event.result.task.id);
            }
        },
        outcome(receipt, command){
            const model=workspace(receipt.installation), value=receipt.result;
            model.updated=0;lastStamp="";
            const ended=receipt.action==="oss_hint" && receipt.status==="failed" && receipt.error==="stale_address";
            model.endedNote=ended && receipt.draft ? sentNotePath(receipt.installation,receipt.draft) : null;
            if(receipt.status!=="succeeded") model.sectionError=ended ? lateNote : ossText(receipt.error || receipt.status);
            if(receipt.action==="oss_hint" && receipt.draft){
                const path=sentNotePath(receipt.installation,receipt.draft);
                const draft=drafts.get(path);
                if(receipt.status==="failed"){
                    remember(path);
                    if(draft){
                        draft.sent=false;
                        draft.error=["stale_address","hint_unavailable"].includes(receipt.error) ?
                            savedLateNote :
                            ossText(receipt.error || receipt.status);
                        notifyDraft(draft);
                    }
                } else if(draft && receipt.status==="succeeded") {
                    void loadDraft(draft);
                }
            }
            if(receipt.status!=="succeeded") return;
            model.sectionError="";
            if(receipt.action==="oss_routes"){
                model.routeDraft=null;
                if(model.status) model.status={...model.status,executors:value};
            }
            if(receipt.action==="oss_limits") model.quotaDraft=null;
            if(receipt.action==="oss_selection"){
                model.selectionDraft=null;
                if(model.status) model.status={...model.status,selection:value};
            }
            if(receipt.action==="oss_queue" && value?.id){
                const repo=command?.args.issue.match(/^https:\/\/github\.com\/([^/]+\/[^/]+)\/issues\/(\d+)$/);
                if(repo)model.known.set(value.id,{...value,repo:repo[1],number:Number(repo[2])});
                model.focus=value.id;model.issue="";model.expanded=true;model.needsFocus=true;
                model.resetDisclosure=true;model.open.clear();
            }
            if(receipt.action==="oss_hint")model.receipt=value?.receipt;
            if(receipt.action==="oss_discover")model.search=value;
            if(receipt.action==="oss_rights_decide"){
                const {project,...record}=value;
                model.access={repositories:[record]};
            }
            if(receipt.action==="oss_retry" && command){
                const item=model.known.get(command.args.id);
                if(item) model.known.set(item.id,{...item,status:"queued"});
                model.detail=null;
            }
            if(receipt.action==="oss_run")model.detail=null;
        },
        refused(action,installation,args,error){
            if(action!=="oss_hint" || !args.draft) return false;
            const draft=drafts.get(sentNotePath(installation,{...args,...args.draft}));
            if(!draft) return false;
            draft.sent=false;
            draft.error=draftError(error);
            remember(draft.path);
            notifyDraft(draft);
            return true;
        },
        forgetAddresses(){remembered={};addressStorage.removeItem(addressKey);},
        clear(){
            for(const draft of drafts.values()) clearTimeout(draft.timer);
            drafts.clear();serial++;shown=null;workspaces.clear();lastStamp="";root.replaceChildren();
        },
    };
}
