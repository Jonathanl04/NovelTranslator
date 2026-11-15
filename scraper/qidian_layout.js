// Use the reader's computed CSS: protected paragraphs use flex order,
// generated content, mirrored glyphs, and zero-size account-marker elements.
async () => {
  await document.fonts.ready;
  const main = document.querySelector('.chapter-wrapper .relative .print main.content');
  if (!main) throw new Error('Qidian chapter content is missing');
  const generated = (element, style) => {
    const value = style.content;
    if (!value || value === 'none' || value === 'normal') return '';
    if (value.startsWith('attr(')) return element.getAttribute(value.slice(5, -1)) || '';
    // Computed content serializes CSS strings, including escaped characters.
    return [...value.matchAll(/"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'/g)]
      .map(m => (m[1] ?? m[2]).replace(/\\([0-9a-f]{1,6})\s?|\\(.)/gi,
        (_, hex, char) => hex ? String.fromCodePoint(parseInt(hex, 16)) : char)).join('');
  };
  const mirrored = style => {
    if (!style.transform || style.transform === 'none') return false;
    return new DOMMatrixReadOnly(style.transform).a < 0;
  };
  const walk = (element, flip = false) => {
    if (element.matches('.review, .sy-0, script, style, aside')) return [];
    const style = getComputedStyle(element);
    if (style.display === 'none' || style.visibility === 'hidden' ||
        Number(style.opacity) === 0 || parseFloat(style.fontSize) === 0) return [];
    flip = flip !== mirrored(style);
    const tokens = [];
    const add = (text, css, reflection) => {
      if (css.display !== 'none' && parseFloat(css.fontSize) !== 0) {
        for (const char of text) tokens.push({char, flip: reflection});
      }
    };
    const before = getComputedStyle(element, '::before');
    add(generated(element, before), before, flip !== mirrored(before));
    let children = [...element.childNodes];
    if (style.display.includes('flex') || style.display.includes('grid')) {
      children.sort((a, b) => (a.nodeType === 1 ? Number(getComputedStyle(a).order) : 0) -
        (b.nodeType === 1 ? Number(getComputedStyle(b).order) : 0));
    }
    for (const node of children) {
      if (node.nodeType === Node.TEXT_NODE) add(node.textContent, style, flip);
      else if (node.nodeType === Node.ELEMENT_NODE) tokens.push(...walk(node, flip));
    }
    const after = getComputedStyle(element, '::after');
    add(generated(element, after), after, flip !== mirrored(after));
    return tokens;
  };
  // Paragraphs away from the viewport hold plausible decoy text (swapped names,
  // negations, pronouns); the real text is only present while one is on screen.
  // Read each paragraph in view, after the swap has settled.
  const paragraphs = [...main.querySelectorAll(':scope > p')];
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const inView = p => {
    const rect = p.getBoundingClientRect();
    return rect.top >= 0 && rect.bottom <= innerHeight;
  };
  const result = [];
  while (result.length < paragraphs.length) {
    const first = result.length;
    paragraphs[first].scrollIntoView({block: 'start'});
    await frame();
    await frame();
    let last = first + 1;  // always take the first, even if taller than the viewport
    while (last < paragraphs.length && inView(paragraphs[last])) last++;
    const visible = paragraphs.slice(first, last);
    const snapshot = () => visible.map(p => p.innerHTML).join('\n');
    const deadline = performance.now() + 5000;
    for (let before = snapshot(), stable = 0; stable < 2;) {
      if (performance.now() > deadline) throw new Error('Qidian chapter text did not settle');
      await sleep(60);
      const now = snapshot();
      stable = now === before ? stable + 1 : 0;
      before = now;
    }
    if (!visible.every(p => p.isConnected)) throw new Error('Qidian chapter content changed while reading');
    const tokens = visible.map(p => walk(p));
    result.push(...tokens);
  }
  return result;
}
