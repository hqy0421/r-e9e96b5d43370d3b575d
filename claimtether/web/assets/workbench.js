"use strict";

const byId = (id) => document.getElementById(id);
const verdicts = {
    supported: "得到支持", refuted: "存在反证", conflicting: "证据冲突", unsupported: "未获支持"
};
const relations = { support: "支持", refute: "反证", context: "背景证据" };
const reasons = {
    population_mismatch: "人群不同", intervention_mismatch: "干预不同", comparator_mismatch: "对照不同",
    outcome_mismatch: "观察指标不同", method_mismatch: "研究方法不同", dimension_mismatch: "效应量纲不同",
    outside_current_retrieval: "超出本次检索", unverified_quote: "引文无法核回原文"
};
const scopeFields = {
    population: ["人群", "adult", { adult: "成人步道", school: "学校步道", plaza: "广场" }],
    intervention: ["干预", "canopy", { canopy: "遮阴" }],
    comparator: ["对照", "open", { open: "开放路段" }],
    outcome: ["指标", "surface-cooling", { "surface-cooling": "午间路表降温", "evening-cooling": "傍晚降温", dampness: "地面湿润率", noise: "噪声变化" }],
    method: ["研究方法", "paired-field", { "paired-field": "配对测量", observational: "观察研究" }],
    unit: ["单位", "c", { c: "°C 温差", f: "°F 温差", pp: "百分点", ratio: "相对变化比例", percent: "相对变化百分比" }],
    threshold: ["最低效应", "2"]
};
let manuscript = null;
let editions = {};

const unitLabel = (unit) => scopeFields.unit[2][unit] ?? unit;

function node(tag, text) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    return el;
}

function field(name, caption, initial, choices) {
    const label = node("label", caption);
    const input = node(choices ? "select" : "input");
    input.name = name;
    input.required = true;
    if (choices) {
        for (const [value, labelText] of Object.entries(choices)) {
            const option = node("option", labelText);
            option.value = value;
            input.append(option);
        }
    }
    input.value = initial;
    label.append(input);
    return label;
}

async function request(url, data) {
    const opts = data === undefined ? {} : {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data)
    };
    const response = await fetch(url, opts);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error);
    return body;
}

function onSubmit(form, action) {
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = form.querySelector("button");
        button.disabled = true;
        try {
            await action(new FormData(form));
            byId("status").textContent = manuscript ? "文稿编号 " + manuscript.id : "";
        } catch (error) {
            byId("status").textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
}

function update(doc) {
    manuscript = doc;
    byId("workspace").hidden = false;
    byId("reference").value = doc.id;
    byId("claims").replaceChildren(...doc.claims.map(claimCard));
}

function actionUrl(claim, action) {
    return "/api/manuscripts/" + manuscript.id + "/claims/" + claim.key + "/" + action;
}

function scopeForm(claim) {
    const form = node("form");
    const layout = node("div");
    layout.className = "layout";
    for (const [name, [caption, initial, choices]] of Object.entries(scopeFields)) {
        layout.append(field(name, caption, claim.scope?.[name] ?? initial, choices));
    }
    form.append(layout, node("button", "保存核验范围"));
    onSubmit(form, async (data) => update(await request(actionUrl(claim, "scope"), {
        ...Object.fromEntries(data), revision: manuscript.revision
    })));
    return form;
}

function checkForm(claim) {
    const form = node("form");
    const layout = node("div");
    layout.className = "layout";
    for (const [study, published] of Object.entries(editions)) {
        const choices = Object.fromEntries([["latest", "最新"], ...published.map((id) => [id, id])]);
        const used = claim.run?.editions[study];
        layout.append(field(study, study + " 版次", used === published.at(-1) ? "latest" : used ?? "latest", choices));
    }
    form.append(layout, node("button", "检索并核验证据"));
    onSubmit(form, async (data) => {
        const pins = Object.fromEntries([...data].filter(([, edition]) => edition !== "latest"));
        update(await request(actionUrl(claim, "check"), { pins, revision: manuscript.revision }));
    });
    return form;
}

function reviewForm(claim) {
    const run = claim.run;
    const form = node("form");
    form.append(node("h4", "核验结果 · " + verdicts[run.recommendation]));
    if (run.abstention) form.append(node("p", "当前候选中没有与声明范围和量纲同时匹配的证据。"));
    const candidates = node("fieldset");
    candidates.append(node("legend", "纳入审阅记录的引文"));
    const list = node("ul");
    for (const candidate of run.candidates) {
        const citation = candidate.citation;
        const row = node("li");
        const label = node("label");
        const check = node("input");
        check.type = "checkbox";
        check.name = "citations";
        check.value = candidate.key;
        label.append(check, document.createTextNode(" " + relations[candidate.relation] + " · " +
            citation.title + " · " + citation.edition + " · " + citation.quote));
        row.append(label);
        if (candidate.reasons.length) row.append(node("small", "（" + candidate.reasons.map(reason => reasons[reason]).join("、") + "）"));
        const excerpt = node("details");
        excerpt.append(node("summary", "查看原文与位置"), node("p", citation.passage),
                       node("small", citation.key + " [" + citation.start + ", " + citation.end + ")"));
        row.append(excerpt);
        list.append(row);
    }
    candidates.append(list);
    form.append(candidates);
    for (const rejected of run.rejected) {
        form.append(node("p", rejected.key + " · " + reasons[rejected.reason]));
    }
    form.append(field("verdict", "人工裁决", run.recommendation, verdicts), field("reason", "裁决理由", ""));
    form.append(node("button", "保存人工审阅"));
    onSubmit(form, async (data) => {
        const result = await request(actionUrl(claim, "review"), {
            revision: manuscript.revision, run_id: run.id, verdict: data.get("verdict"),
            reason: data.get("reason"), citations: data.getAll("citations")
        });
        update(result.manuscript);
    });
    return form;
}

function candidateRow(candidate, label) {
    const citation = candidate.citation;
    const row = node("li");
    row.append(label ?? document.createTextNode(relations[candidate.relation] + " · " +
        citation.title + " · " + citation.edition + " · " + citation.quote));
    if (candidate.reasons.length) row.append(node("small", "（" + candidate.reasons.map(reason => reasons[reason]).join("、") + "）"));
    return row;
}

function previewView(run) {
    const box = node("div");
    box.append(node("h4", "预看 · " + verdicts[run.recommendation] + "（预看结果不能签署）"));
    if (run.abstention) box.append(node("p", "当前候选中没有与声明范围和量纲同时匹配的证据。"));
    const list = node("ul");
    for (const candidate of run.candidates) list.append(candidateRow(candidate));
    box.append(list);
    for (const rejected of run.rejected) box.append(node("p", rejected.key + " · " + reasons[rejected.reason]));
    return box;
}

function ambiguityPanel(claim) {
    const panel = node("section");
    panel.append(node("h4", "量纲歧义待澄清"));
    panel.append(node("p", "声明中的百分比未注明口径，既可理解为百分点，也可理解为相对变化。" +
        "澄清前可分别预看候选，但不能签署正式结论。"));
    for (const item of claim.ambiguity.interpretations) {
        const block = node("div");
        block.append(node("p", "解释 " + item.key + " · " + unitLabel(item.scope.unit) +
            " · 最低效应 " + item.scope.threshold));
        const previewForm = node("form");
        previewForm.append(node("button", "预看该解释的候选"));
        onSubmit(previewForm, async () => update(await request(actionUrl(claim, "preview"), {
            interpretation: item.key, pins: {}, revision: manuscript.revision
        })));
        block.append(previewForm);
        const preview = claim.previews?.[item.key];
        if (preview) block.append(previewView(preview));
        panel.append(block);
    }
    const form = node("form");
    const layout = node("div");
    layout.className = "layout";
    const choices = Object.fromEntries(claim.ambiguity.interpretations.map(
        (item) => [item.key, item.key + " · " + unitLabel(item.scope.unit)]));
    layout.append(field("interpretation", "采纳的解释", claim.ambiguity.interpretations[0].key, choices),
                  field("reason", "澄清理由", ""));
    form.append(layout, node("button", "确认解释并采用"));
    onSubmit(form, async (data) => update(await request(actionUrl(claim, "clarify"), {
        interpretation: data.get("interpretation"), reason: data.get("reason"),
        revision: manuscript.revision
    })));
    panel.append(form);
    return panel;
}

function clarificationHistory(claim) {
    const box = node("div");
    box.append(node("h4", "澄清记录"));
    const list = node("ul");
    for (const record of claim.clarifications) {
        list.append(node("li", "采纳 " + unitLabel(record.scope.unit) + "（最低效应 " +
            record.scope.threshold + "）· 理由：" + record.reason));
    }
    box.append(list);
    return box;
}

function claimCard(claim) {
    const card = node("article");
    card.append(node("h3", claim.text), node("p", "文稿字符 [" + claim.start + ", " + claim.end + ")"),
                scopeForm(claim));
    if (claim.ambiguity) card.append(ambiguityPanel(claim));
    if (claim.scope) card.append(checkForm(claim));
    if (claim.run) card.append(reviewForm(claim));
    if (claim.clarifications?.length) card.append(clarificationHistory(claim));
    if (claim.review_id) {
        const link = node("a", "下载人工审阅记录");
        link.href = "/api/reviews/" + claim.review_id + "/export";
        card.append(link);
    }
    return card;
}

onSubmit(byId("source-form"), async (data) => {
    editions = await request("/api/editions");
    update(await request("/api/manuscripts", { source: data.get("source") }));
});
onSubmit(byId("resume-form"), async (data) => {
    editions = await request("/api/editions");
    const doc = await request("/api/manuscripts/" + encodeURIComponent(data.get("reference").trim()));
    byId("source").value = doc.source;
    update(doc);
});
