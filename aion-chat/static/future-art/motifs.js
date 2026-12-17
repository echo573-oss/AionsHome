'use strict';

// 分类仅用于匹配图集，不限制用户输入。
(function (root) {
  const motifs = [
    /想念|思念|拥抱|和好|粉花|情书/,
    /成长|四季|森林|蕨|春天/,
    /惊喜|彩蛋|恶作剧|庆祝|麦穗|生日/,
    /日常|漂流|勿忘我|故事|远方/,
    /悄悄|秘密|睡前|夜|紫藤/,
    /满天星|纪念|约定|重逢|祝福/,
  ];

  function selectMotif(label, id) {
    const match = motifs.findIndex(pattern => pattern.test(label || ''));
    if (match >= 0) return match;
    let hash = 0;
    for (const ch of String(id)) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
    return hash % motifs.length;
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = selectMotif;
  else root.selectMailMotif = selectMotif;
})(globalThis);
