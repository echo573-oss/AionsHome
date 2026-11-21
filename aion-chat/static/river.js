/* 《河》前端：章节阅读、写作、版本与 Markdown 手稿导入。 */
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const base = "/api/river";
  let chapters = [];
  let navigation = {};
  let navigationFailed = false;
  let navigationRequest = 0;
  let directoryMode = "volume";
  let activeSearch = "";
  let showArchived = false;
  let directoryRequest = 0;
  const groupState = new Map();
  let current = null;
  let editingId = null;
  let editVersion = null;
  let editorDirty = false;
  let chapterRequest = 0;
  let notesRequest = 0;
  let toastTimer = 0;
  let searchTimer = 0;
  let finderTimer = 0;

  function toast(message) {
    const node = byId("riverToast");
    node.textContent = message;
    node.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => node.classList.remove("show"), 3300);
  }

  async function requestJson(url, method, payload) {
    const options = {method, credentials: "same-origin", headers: {"Accept": "application/json"}};
    if (payload !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload);
    }
    const response = await fetch(url, options);
    let data;
    try { data = await response.json(); } catch (_) { data = {}; }
    if (!response.ok) {
      const detail = data.detail;
      let message = typeof detail === "string" ? detail : "操作失败（HTTP " + response.status + "）";
      if (Array.isArray(detail)) message = detail.map(item => item.msg || "字段不正确").join("；");
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function request(method, path, payload) {
    return requestJson(base + path, method, payload);
  }

  function dateText(seconds) {
    if (!seconds) return "";
    const date = new Date(seconds * 1000);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleDateString("zh-CN", {year:"numeric", month:"2-digit", day:"2-digit"});
  }

  function cleanList(text, splitLinesOnly) {
    const values = splitLinesOnly ? text.split(/\r?\n/) : text.split(/[\s,，;；]+/);
    return [...new Set(values.map(s => s.trim()).filter(Boolean))];
  }

  function element(tag, className, content) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (content !== undefined && content !== null) el.textContent = content;
    return el;
  }

  function sidebarEntry(chapter) {
    const button = element("button", "river-chapter" + (current && current.id === chapter.id ? " active" : ""));
    button.type = "button";
    button.dataset.id = chapter.id;
    button.setAttribute("aria-current", current && current.id === chapter.id ? "true" : "false");
    const text = element("span");
    text.append(element("span", "river-chapter-name", chapter.title));
    const isDigest = String(chapter.source_key || "").startsWith("DIGEST-RIVER-");
    if (chapter.period_label || isDigest || chapter.status === "archived") {
      const parts = [];
      if (chapter.period_label) parts.push(chapter.period_label);
      if (isDigest) parts.push("记忆续写");
      if (chapter.status === "archived") parts.push("已归档");
      text.append(element("small", "river-chapter-period", parts.join(" · ")));
    }
    button.append(text);
    button.addEventListener("click", () => openChapter(chapter.id, true));
    return button;
  }

  function drawSidebar() {
    const list = byId("chapterList");
    const scroll = list.scrollTop;
    list.replaceChildren();
    const visible = chapters.filter(chapter => showArchived || chapter.status !== "archived");
    const volumeMode = directoryMode === "volume";
    byId("volumeMode").setAttribute("aria-pressed", String(volumeMode));
    byId("echoMode").setAttribute("aria-pressed", String(!volumeMode));
    if (activeSearch) {
      visible.forEach(chapter => list.append(sidebarEntry(chapter)));
      if (!visible.length) list.append(element("p", "river-directory-hint", "没有找到匹配的篇章。"));
    } else {
      const groups = window.RiverDirectory.buildDirectory(chapters, navigation, directoryMode, showArchived);
      for (const group of groups) {
        const details = element("details", "river-directory-group");
        const isCurrent = current && group.items.some(item => item.chapter?.id === current.id);
        details.open = groupState.get(group.id) === true;
        const summary = element("summary");
        summary.append(element("span", "", group.title), element("small", "", String(group.items.length)));
        if (isCurrent) summary.classList.add("contains-current");
        summary.addEventListener("click", () => groupState.set(group.id, !details.open));
        details.append(summary);
        for (const {chapter, title} of group.items) {
          details.append(chapter ? sidebarEntry(chapter) :
            element("p", "river-directory-hint river-unavailable", title + " · 未找到篇章"));
        }
        list.append(details);
      }
      if (!groups.length && !volumeMode) {
        list.append(element("p", "river-directory-hint", navigationFailed ? "暂时读不到回声索引。" : "还没有载入回声索引。"));
      }
    }
    list.scrollTop = scroll;
    const themeCount = (navigation.themes || []).length;
    byId("chapterCount").textContent = !activeSearch && !volumeMode
      ? (themeCount ? themeCount + " 个主题 · 一篇可以出现在多个主题" : "")
      : (visible.length ? (activeSearch ? "找到 " : "共 ") + visible.length + " 篇" : "");
  }

  async function loadNavigation() {
    const ticket = ++navigationRequest;
    try {
      const loaded = await request("GET", "/navigation");
      if (ticket !== navigationRequest) return;
      navigation = loaded;
      navigationFailed = false;
    } catch (_) {
      if (ticket !== navigationRequest) return;
      navigationFailed = true;
    }
    drawSidebar();
  }

  function changeDirectory(mode) {
    directoryMode = mode;
    if (byId("chapterSearch").value || activeSearch) {
      byId("chapterSearch").value = "";
      clearTimeout(searchTimer);
      refreshChapters().catch(error => toast(error.message));
    } else drawSidebar();
  }

  async function refreshChapters(preferId) {
    const ticket = ++directoryRequest;
    const search = byId("chapterSearch").value.trim();
    const archived = byId("showArchived").checked;
    const query = "?include_archived=true&q=" + encodeURIComponent(search);
    let offset = 0;
    const all = [];
    let total = 0;
    do {
      const response = await request("GET", "/chapters" + query + "&limit=300&offset=" + offset);
      if (ticket !== directoryRequest || search !== byId("chapterSearch").value.trim()) return;
      all.push(...response.items);
      total = response.total;
      if (!response.items.length) break;
      offset = all.length;
    } while (offset < total && offset < 3000);
    chapters = all;
    activeSearch = search;
    showArchived = archived;
    if (offset < total) toast("目录较长，当前展示前 3000 篇");
    drawSidebar();
    if (preferId) {
      await openChapter(preferId);
      return;
    }
    if (current || search) return;
    const deepLink = new URLSearchParams(location.search).get("chapter");
    if (deepLink && await openChapter(deepLink)) return;
    const groups = window.RiverDirectory.buildDirectory(chapters, navigation, "volume", archived);
    const first = groups[0]?.items[0]?.chapter;
    if (first) await openChapter(first.id);
    else showEmpty();
  }

  function showEmpty() {
    current = null;
    byId("readerArticle").hidden = true;
    byId("readerEmpty").hidden = false;
    drawSidebar();
  }

  function dateTimeText(seconds) {
    if (!seconds) return "";
    const date = new Date(seconds * 1000);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleString("zh-CN", {year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit"});
  }

  function drawLinkedMemories(items) {
    const host = byId("linkedMemories");
    host.replaceChildren();
    if (!items.length) {
      host.append(element("p", "", "还没有关联原子记忆。"));
      return;
    }
    items.forEach(memory => {
      const entry = element("div", "river-memory-line");
      const head = element("div", "river-source-head");
      head.append(element("small", "", memory.id + (memory.archive_state === "cold" ? " · 已归档" : "")));
      if (!memory.missing) {
        const jump = element("a", "river-source-link", "记忆库 ↗");
        jump.href = "/memory?store=main";
        head.append(jump);
      }
      entry.append(head);
      entry.append(element("div", "", memory.missing ? "原记忆已不存在或还未导入" : memory.content));
      host.append(entry);
    });
  }

  function drawMarginNotes(items, chapterVersion) {
    const host = byId("riverMarginItems");
    host.replaceChildren();
    byId("readerMargins").hidden = !items.length;
    byId("readerArticle").classList.toggle("has-margins", Boolean(items.length));
    for (const note of items) {
      const entry = element("div", "river-margin-note");
      const meta = ["岚 · 重读", dateTimeText(note.created_at)];
      if (note.chapter_version !== chapterVersion) meta.push("读的是第 " + note.chapter_version + " 版");
      entry.append(element("small", "river-margin-meta", meta.filter(Boolean).join(" · ")));
      entry.append(element("p", "river-margin-text", note.body));
      host.append(entry);
    }
  }

  async function refreshCurrentMarginNotes() {
    const reading = current;
    if (!reading) return;
    const ticket = ++notesRequest;
    const chapter = await request("GET", "/chapters/" + encodeURIComponent(reading.id));
    if (current === reading && ticket === notesRequest) {
      drawMarginNotes(chapter.margin_notes || [], reading.version);
    }
  }

  function drawChapter(chapter) {
    current = chapter;
    byId("readerEmpty").hidden = true;
    byId("readerArticle").hidden = false;
    const sourceKey = String(chapter.source_key || "").trim().toUpperCase();
    const volume = (navigation.volumes || []).find(group => group.keys.includes(sourceKey));
    byId("readerKicker").textContent =
      (volume ? volume.title : "《河》") +
      (chapter.period_label ? " · " + chapter.period_label : "");
    byId("readerTitle").textContent = chapter.title;
    byId("readerSubtitle").textContent = chapter.subtitle || " ";
    byId("readerBody").textContent = chapter.content;
    const hasReflection = Boolean(chapter.reflection.trim());
    byId("readerReflection").hidden = !hasReflection;
    byId("reflectionText").textContent = chapter.reflection;
    drawMarginNotes(chapter.margin_notes || [], chapter.version);
    byId("archiveButton").textContent = chapter.status === "archived" ? "取消归档" : "归档";
    const isDigest = String(chapter.source_key || "").startsWith("DIGEST-RIVER-");
    byId("readerFooter").textContent = "版本 " + chapter.version +
      "  ·  " + dateText(chapter.updated_at) + " 更新" +
      (chapter.source_key ? "  ·  " + chapter.source_key : "") +
      (isDigest ? "  ·  记忆自动续写" : "");
    const sourceRefs = byId("sourceRefs");
    sourceRefs.replaceChildren();
    const links = Array.isArray(chapter.source_links) && chapter.source_links.length
      ? chapter.source_links
      : (chapter.source_refs || []).map(ref => ({ref, kind: "note", available: false}));
    links.forEach(item => {
      const box = element("div", "river-source-line");
      if (item.available && item.href) {
        const head = element("div", "river-source-head");
        const metaText = (item.window_title || (item.kind === "chatroom" ? "群聊" : "私聊")) +
          (item.created_at ? " · " + dateTimeText(item.created_at) : "") +
          " · " + item.ref;
        head.append(element("span", "river-source-meta", metaText));
        const jump = element("a", "river-source-link", "打开对话 ↗");
        jump.href = item.href;
        jump.target = "_top";
        head.append(jump);
        box.append(head);
        if (item.snippet) box.append(element("div", "river-source-snippet", item.snippet));
      } else {
        box.textContent = item.ref || "";
      }
      sourceRefs.append(box);
    });
    if (!links.length) sourceRefs.append(element("p", "", "暂未记录原文线索。"));
    drawLinkedMemories(chapter.linked_memories || []);
    byId("sourceCount").textContent =
      "(" + ((chapter.source_refs || []).length + (chapter.memory_ids || []).length) + ")";
    drawSidebar();
  }

  async function openChapter(id, fromDirectory = false) {
    const ticket = ++chapterRequest;
    try {
      const item = await request("GET", "/chapters/" + encodeURIComponent(id));
      if (ticket !== chapterRequest) return false;
      drawChapter(item);
      byId("riverReader").scrollTop = 0;
      if (fromDirectory && window.matchMedia("(max-width:740px)").matches) {
        byId("riverReader").scrollIntoView({block: "start"});
      }
      if (location.pathname === "/river") {
        const url = new URL(location.href);
        url.searchParams.set("chapter", item.id);
        history.replaceState(null, "", url.pathname + url.search);
      }
      return true;
    } catch (error) {
      if (ticket === chapterRequest) toast(error.message);
      return false;
    }
  }

  function formValues() {
    return {
      title: byId("editTitle").value.trim(),
      source_key: byId("editSourceKey").value.trim(),
      subtitle: byId("editSubtitle").value.trim(),
      period_label: byId("editPeriod").value.trim(),
      content: byId("editContent").value.trim(),
      reflection: byId("editReflection").value.trim(),
      source_refs: cleanList(byId("editSources").value, true),
      memory_ids: cleanList(byId("editMemoryIds").value, false),
      status: byId("editStatus").value,
      ...(editingId ? {expected_version: editVersion} : {})
    };
  }

  function showEditor(chapter) {
    editingId = chapter ? chapter.id : null;
    editVersion = chapter ? chapter.version : null;
    byId("editorHeading").textContent = chapter ? "编辑 · " + chapter.title : "写一篇《河》";
    byId("editTitle").value = chapter ? chapter.title : "";
    byId("editSourceKey").value = chapter ? chapter.source_key : "";
    byId("editPeriod").value = chapter ? chapter.period_label : "";
    byId("editSubtitle").value = chapter ? chapter.subtitle : "";
    byId("editContent").value = chapter ? chapter.content : "";
    byId("editReflection").value = chapter ? chapter.reflection : "";
    byId("editSources").value = chapter ? (chapter.source_refs || []).join("\n") : "";
    byId("editMemoryIds").value = chapter ? (chapter.memory_ids || []).join("\n") : "";
    byId("editStatus").value = chapter ? chapter.status : "draft";
    byId("memorySearch").value = "";
    byId("memorySearchResults").replaceChildren();
    byId("editorMessage").textContent = "";
    editorDirty = false;
    byId("editorOverlay").hidden = false;
    byId("editTitle").focus();
  }

  function closeEditor(force) {
    if (!force && editorDirty && !confirm("这次修改还没有保存，确定离开吗？")) return;
    byId("editorOverlay").hidden = true;
    editingId = null;
    editVersion = null;
    editorDirty = false;
  }

  async function submitEditor(event) {
    event.preventDefault();
    const btn = byId("saveChapter");
    const values = formValues();
    if (!values.title || !values.content) {
      byId("editorMessage").textContent = "标题与正文都要填写。";
      return;
    }
    btn.disabled = true;
    byId("editorMessage").textContent = "";
    try {
      const saved = editingId
        ? await request("PUT", "/chapters/" + encodeURIComponent(editingId), values)
        : await request("POST", "/chapters", values);
      closeEditor(true);
      await refreshChapters(saved.id);
      toast("这一篇已经保存。");
    } catch (error) {
      byId("editorMessage").textContent = error.message;
      if (error.status === 409) byId("editorMessage").textContent += "（草稿还在编辑框中，请保留内容）";
    } finally {
      btn.disabled = false;
    }
  }

  async function setArchive() {
    if (!current) return;
    const chapterId = current.id;
    const next = current.status === "archived" ? "draft" : "archived";
    if (next === "archived" && !confirm("将这一篇归档？正文与历史版本都会保留。")) return;
    const values = {...current, status: next, expected_version: current.version};
    delete values.id;
    delete values.linked_memories;
    delete values.source_links;
    delete values.margin_notes;
    delete values.created_at;
    delete values.updated_at;
    delete values.version;
    delete values.sort_order;
    try {
      await request("PUT", "/chapters/" + encodeURIComponent(chapterId), values);
      await refreshChapters(current?.id === chapterId ? chapterId : undefined);
      toast(next === "archived" ? "已经归档。可以勾选「显示归档章节」找回。" : "已恢复为草稿。");
    } catch (error) { toast(error.message); }
  }

  async function openHistory() {
    if (!current) return;
    try {
      const data = await request("GET", "/chapters/" + encodeURIComponent(current.id) + "/revisions");
      const host = byId("historyItems");
      host.replaceChildren();
      if (!data.items.length) host.append(element("p", "", "这篇还没有旧版本。"));
      data.items.forEach(entry => {
        const row = element("div", "river-history-item");
        row.append(element("span", "", "第 " + entry.version + " 版 · " + dateText(entry.saved_at) + "\n" + entry.title));
        const button = element("button", "", "恢复这一版");
        button.type = "button";
        button.addEventListener("click", () => restore(entry.version));
        row.append(button);
        host.append(row);
      });
      byId("historyOverlay").hidden = false;
    } catch (error) { toast(error.message); }
  }

  async function restore(version) {
    if (!current || !confirm("恢复第 " + version + " 版？当前版本会先保留到修改历史中。")) return;
    const id = current.id;
    try {
      await request("POST", "/chapters/" + encodeURIComponent(id) + "/restore", {
        version, expected_version: current.version
      });
      byId("historyOverlay").hidden = true;
      await refreshChapters(id);
      toast("已恢复旧版本，之前的内容仍然保留。");
    } catch (error) { toast(error.message); }
  }

  async function findMemories() {
    const query = byId("memorySearch").value.trim();
    const host = byId("memorySearchResults");
    host.replaceChildren();
    if (query.length < 2) return;
    try {
      const results = await request("GET", "/memory-search?q=" + encodeURIComponent(query));
      if (byId("memorySearch").value.trim() !== query) return;
      if (!results.items.length) host.append(element("p", "", "没有找到对应记忆。"));
      results.items.forEach(mem => {
        const btn = element("button", "river-find-result");
        btn.type = "button";
        btn.append(element("strong", "", mem.id + (mem.archive_state === "cold" ? " · 已归档" : "")));
        btn.append(element("span", "", mem.content));
        btn.addEventListener("click", () => {
          const ids = cleanList(byId("editMemoryIds").value, false);
          if (!ids.includes(mem.id)) ids.push(mem.id);
          byId("editMemoryIds").value = ids.join("\n");
          editorDirty = true;
          toast("已经关联这条记忆。");
        });
        host.append(btn);
      });
    } catch (error) { host.append(element("p", "", error.message)); }
  }

  function parseManuscript(markdown) {
    // Matches the chapters produced under Lan Memory/搬家施工/河.
    const pattern = /^##\s+([a-z0-9_-]+-RIVER-\d+)\s*[｜|]\s*(.+?)\s*$/gim;
    const matches = Array.from(markdown.matchAll(pattern));
    return matches.map((match, index) => {
      const start = match.index + match[0].length;
      const end = index + 1 < matches.length ? matches[index + 1].index : markdown.length;
      const fragment = markdown.slice(start, end).trim();
      const sourceLine = fragment.match(/^\*\*原文来源\*\*[：:]\s*(.+)$/m);
      const memoryLine = fragment.match(/^\*\*关联记忆\*\*[：:]\s*(.+)$/m);
      const sourceRefs = [];
      if (sourceLine) sourceRefs.push(sourceLine[1].trim());
      // RAW-...-AM ids are manuscript references, not yet AionsHome mem_* ids.
      if (memoryLine) sourceRefs.push("原子记忆卡片：" + memoryLine[1].trim());
      const firstFooter = fragment.search(/^\*\*(?:原文来源|关联记忆|后续线索)\*\*[：:]/m);
      const body = (firstFooter >= 0 ? fragment.slice(0, firstFooter) : fragment).trim();
      return {
        source_key: match[1], title: match[2].trim(), subtitle: "",
        period_label: "", content: body, reflection: "",
        source_refs: sourceRefs, memory_ids: [], status: "draft"
      };
    }).filter(item => item.title && item.content);
  }

  async function importFile(file) {
    const text = await file.text();
    const imported = parseManuscript(text);
    if (!imported.length) {
      toast("没有找到符合格式的篇章标题：## RAW-0005-RIVER-0001｜标题");
      return;
    }
    if (!confirm("发现 " + imported.length + " 篇散文。导入为《河》的草稿？已有相同手稿编号会跳过。")) return;
    let saved = 0, skipped = 0, failed = 0, lastId = null;
    byId("importButton").disabled = true;
    try {
      for (const chapter of imported) {
        try {
          const result = await request("POST", "/chapters", chapter);
          saved += 1;
          lastId = result.id;
        } catch (error) {
          if (error.status === 409) skipped += 1;
          else failed += 1;
        }
      }
      await refreshChapters(lastId);
      toast("导入完成：新增 " + saved + " 篇，跳过重复 " + skipped + " 篇" +
        (failed ? "，失败 " + failed + " 篇" : "") + "。");
    } finally {
      byId("importButton").disabled = false;
    }
  }

  let digestBusy = false;

  const DECISION_LABELS = {
    written: "新写草稿",
    reflection_added: "追加后来",
    skipped: "已跳过",
    error: "调用失败",
  };

  function renderDigestStatus(status) {
    byId("riverDigestToggle").checked = Boolean(status.enabled);
    byId("digestStatusMeta").textContent =
      "主记忆锚点：" + (status.anchor_label || "从未整理") +
      " · 待整理新消息：" + (status.pending_count ?? 0) + " 条" +
      " · 自动续写篇章：" + (status.digest_chapter_count ?? 0) + " 篇" +
      " · 上次写入至：" + (status.last_written_label || "尚无续写记录");

    const host = byId("digestRunsList");
    host.replaceChildren();
    const runs = Array.isArray(status.runs) ? status.runs : [];
    if (!runs.length) {
      host.append(element("p", "river-digest-empty", "还没有过记忆续写判断记录。开启上方开关后，每次整理主记忆时会自动评估。"));
      return;
    }
    runs.forEach(run => {
      const card = element("div", "river-digest-run");
      const head = element("div", "river-digest-run-head");
      const badge = element("span", "river-digest-badge " + (run.decision || "skipped"), DECISION_LABELS[run.decision] || run.decision || "已记录");
      head.append(badge);
      head.append(element("time", "", (run.mode === "recent" ? "近期补写 · " : "记忆整理 · ") + (run.created_label || dateTimeText(run.created_at))));
      card.append(head);
      if (run.reason) card.append(element("p", "", run.reason));
      if (run.chapter_id) {
        const jump = element("button", "river-digest-run-link", "打开《" + (run.chapter_title || "这一篇") + "》");
        jump.type = "button";
        jump.addEventListener("click", () => {
          byId("digestOverlay").hidden = true;
          refreshChapters(run.chapter_id).catch(() => openChapter(run.chapter_id));
        });
        card.append(jump);
      }
      host.append(card);
    });
  }

  async function loadDigestStatus(quiet) {
    try {
      const status = await request("GET", "/digest/status");
      renderDigestStatus(status);
      return status;
    } catch (error) {
      if (!quiet) byId("digestRunFeedback").textContent = error.message;
      throw error;
    }
  }

  async function openDigestModal() {
    byId("digestRunFeedback").textContent = "";
    byId("digestOverlay").hidden = false;
    try {
      await loadDigestStatus(false);
    } catch (_) {}
  }

  async function toggleRiverDigest(event) {
    const checkbox = event.target;
    const enabled = Boolean(checkbox.checked);
    checkbox.disabled = true;
    byId("digestRunFeedback").textContent = "";
    try {
      await requestJson("/api/capabilities/river_digest", "PUT", {enabled});
      toast(enabled ? "已开启《河》自动续写" : "已暂停《河》自动续写");
    } catch (error) {
      checkbox.checked = !enabled;
      byId("digestRunFeedback").textContent = error.message;
    } finally {
      checkbox.disabled = false;
    }
  }

  async function runDigestAction(url, payload, runningLabel) {
    if (digestBusy) return;
    digestBusy = true;
    const syncBtn = byId("digestSyncBtn");
    const recentBtn = byId("digestRecentBtn");
    syncBtn.disabled = true;
    recentBtn.disabled = true;
    byId("digestRunFeedback").textContent = runningLabel;
    try {
      const result = await request("POST", url, payload);
      if (result.river_status) renderDigestStatus(result.river_status);
      else await loadDigestStatus(true);
      const createdId = (result.river_generation && result.river_generation.chapter_id) || result.chapter_id || "";
      if (createdId || (result.river_generation && (result.river_generation.written || result.river_generation.reflection_added)) || result.written || result.reflection_added) {
        await loadNavigation();
        await refreshChapters(createdId || undefined);
      }
      const msg = result.message || "处理完成";
      byId("digestRunFeedback").textContent = msg;
      toast(msg);
    } catch (error) {
      byId("digestRunFeedback").textContent = error.message;
    } finally {
      digestBusy = false;
      syncBtn.disabled = false;
      recentBtn.disabled = false;
    }
  }

  byId("volumeMode").addEventListener("click", () => changeDirectory("volume"));
  byId("echoMode").addEventListener("click", () => changeDirectory("echo"));
  byId("chapterSearch").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => refreshChapters().catch(e => toast(e.message)), 220);
  });
  byId("showArchived").addEventListener("change", () => refreshChapters().catch(e => toast(e.message)));
  byId("digestButton").addEventListener("click", openDigestModal);
  byId("closeDigest").addEventListener("click", () => { byId("digestOverlay").hidden = true; });
  byId("riverDigestToggle").addEventListener("change", toggleRiverDigest);
  byId("digestSyncBtn").addEventListener("click", () => runDigestAction("/digest/sync", undefined, "正在整理未总结消息并评估是否续写《河》，请稍候…"));
  byId("digestRecentBtn").addEventListener("click", () => runDigestAction("/digest/continue-recent", {days: 3}, "正在重读最近三天对话并评估是否续写《河》，请稍候…"));
  byId("digestOverlay").addEventListener("click", e => {
    if (e.target === byId("digestOverlay")) byId("digestOverlay").hidden = true;
  });
  byId("newButton").addEventListener("click", () => showEditor());
  byId("emptyNewButton").addEventListener("click", () => showEditor());
  byId("editButton").addEventListener("click", () => current && showEditor(current));
  byId("closeEditor").addEventListener("click", () => closeEditor(false));
  byId("cancelEdit").addEventListener("click", () => closeEditor(false));
  byId("editorForm").addEventListener("submit", submitEditor);
  byId("editorForm").addEventListener("input", () => { editorDirty = true; });
  byId("archiveButton").addEventListener("click", setArchive);
  byId("historyButton").addEventListener("click", openHistory);
  byId("closeHistory").addEventListener("click", () => { byId("historyOverlay").hidden = true; });
  byId("memorySearch").addEventListener("input", () => {
    clearTimeout(finderTimer);
    finderTimer = setTimeout(findMemories, 260);
  });
  byId("importButton").addEventListener("click", () => byId("manuscriptFile").click());
  byId("manuscriptFile").addEventListener("change", async event => {
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (file) {
      try { await importFile(file); } catch (error) { toast("导入中断：" + error.message); }
    }
  });
  byId("editorOverlay").addEventListener("click", e => {
    if (e.target === byId("editorOverlay")) closeEditor(false);
  });
  byId("historyOverlay").addEventListener("click", e => {
    if (e.target === byId("historyOverlay")) byId("historyOverlay").hidden = true;
  });
  window.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    if (!byId("digestOverlay").hidden) byId("digestOverlay").hidden = true;
    else if (!byId("historyOverlay").hidden) byId("historyOverlay").hidden = true;
    else if (!byId("editorOverlay").hidden) closeEditor(false);
  });
  window.addEventListener("beforeunload", event => {
    if (editorDirty && !byId("editorOverlay").hidden) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  if (typeof connectRetainedPageWS === "function") {
    connectRetainedPageWS(msg => {
      if (!msg || !msg.type) return;
      if (msg.type === "river_changed") {
        if (msg.data?.action === "margin_note_added") {
          if (current?.id === msg.data.id) refreshCurrentMarginNotes().catch(() => {});
          return;
        }
        if (!editorDirty || byId("editorOverlay").hidden) {
          const changedId = msg.data?.id;
          loadNavigation().catch(() => {});
          refreshChapters(current && changedId === current.id ? changedId : undefined).catch(() => {});
        }
      } else if (msg.type === "river_digest_changed") {
        if (!byId("digestOverlay").hidden) loadDigestStatus(true).catch(() => {});
        const d = msg.data && msg.data.decision;
        if (d === "written" || d === "reflection_added") {
          toast("《河》新增了记忆续写：" + (msg.data.chapter_title || "新篇章"));
        }
      } else if (msg.type === "capability_config_changed" && msg.data && msg.data.key === "river_digest") {
        byId("riverDigestToggle").checked = Boolean(msg.data.enabled);
      }
    }, {
      reconcile: () => {
        loadNavigation().catch(() => {});
        if (!editorDirty || byId("editorOverlay").hidden) refreshChapters().catch(() => {});
        refreshCurrentMarginNotes().catch(() => {});
        if (!byId("digestOverlay").hidden) loadDigestStatus(true).catch(() => {});
      }
    });
  }
  loadNavigation().then(() => refreshChapters()).catch(error => toast("读取《河》失败：" + error.message));
})();
