/* 《河》卷次和主题使用手稿编号连接；新篇不需要先编入某卷。 */
(() => {
  "use strict";
  function buildDirectory(chapters, navigation, mode, showArchived = false) {
    const key = value => String(value || "").trim().toUpperCase();
    const visible = chapters.filter(chapter => showArchived || chapter.status !== "archived");
    const byKey = new Map(visible.filter(chapter => key(chapter.source_key)).map(chapter => [key(chapter.source_key), chapter]));
    if (mode === "echo") {
      const hidden = new Set(chapters.filter(chapter => !showArchived && chapter.status === "archived").map(chapter => key(chapter.source_key)));
      return (navigation.themes || []).map((theme, index) => ({
        id: "theme-" + index, title: theme.title,
        items: theme.entries.filter(entry => !hidden.has(key(entry.key))).map(entry => ({
          title: entry.title, chapter: byKey.get(key(entry.key))
        }))
      })).filter(group => group.items.length);
    }
    const assigned = new Set();
    const groups = (navigation.volumes || []).map((volume, index) => ({
      id: "volume-" + index, title: volume.title,
      items: volume.keys.flatMap(sourceKey => {
        const chapter = byKey.get(key(sourceKey));
        if (!chapter || assigned.has(chapter.id)) return [];
        assigned.add(chapter.id);
        return [{chapter}];
      })
    })).filter(group => group.items.length);
    const others = visible.filter(chapter => !assigned.has(chapter.id));
    if (others.length) {
      groups.push({id: "unfiled", title: "未编入卷", items: others.map(chapter => ({chapter}))});
    }
    return groups;
  }

  if (typeof module === "object" && module.exports) module.exports = {buildDirectory};
  else window.RiverDirectory = {buildDirectory};
})();
