// Markdown -> 打印级 HTML（配合 Chrome headless 转 PDF）
// 用法: node md2pdf.mjs <输入.md> <输出.html>
// 说明: 解析 Obsidian ![[wiki|240]] 图片嵌入，按 A4 排版
import { readFileSync, writeFileSync, existsSync } from 'fs';
import path from 'path';
import { marked } from 'marked';

const VAULT = process.cwd();
const [src, out] = process.argv.slice(2);
if (!src || !out) {
  console.error('用法: node md2pdf.mjs <输入.md> <输出.html>');
  process.exit(1);
}

const raw = readFileSync(src, 'utf8');

// 1. 拆 frontmatter
let body = raw;
let fm = {};
const m = raw.match(/^---\n([\s\S]*?)\n---\n/);
if (m) {
  body = raw.slice(m[0].length);
  m[1].split('\n').forEach((line) => {
    const i = line.indexOf(':');
    if (i > 0) fm[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  });
}

// 2. wiki 图片 -> <img>（源文档在表格里写作 \|240，路径尾部可能带转义反斜杠）
const missing = [];
body = body.replace(/!\[\[([^\]]+?)\]\]/g, (_, inner) => {
  const [p0, w0] = inner.split('|');
  const p = p0.replace(/\\+$/, '').trim();
  const w = w0 && /^\d+$/.test(w0.trim()) ? w0.trim() : null;
  const abs = path.join(VAULT, p);
  if (!existsSync(abs)) missing.push(p);
  const url = 'file://' + abs.split(path.sep).map(encodeURIComponent).join('/');
  return `<img src="${url}"${w ? ` width="${w}"` : ''} alt="">`;
});

// 3. 表格列数归一（源文档里 `| | |` 表头只有 2 列，数据行 3 列会被丢）
const lines = body.split('\n');
const isTableLine = (l) => l.includes('|') && l.trim() !== '';
const isDelim = (l) => /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(l) && l.includes('-');
const splitCells = (l) =>
  l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
for (let i = 0; i < lines.length - 1; i++) {
  if (!isTableLine(lines[i]) || !isDelim(lines[i + 1])) continue;
  let j = i + 2;
  while (j < lines.length && isTableLine(lines[j])) j++;
  const block = lines.slice(i, j);
  const cols = Math.max(...block.map((l) => splitCells(l).length));
  if (block.some((l) => splitCells(l).length !== cols)) {
    for (let k = i; k < j; k++) {
      const cells = splitCells(lines[k]);
      const fill = k === i + 1 ? '---' : '';
      while (cells.length < cols) cells.push(fill);
      lines[k] = '| ' + cells.join(' | ') + ' |';
    }
  }
  i = j - 1;
}
body = lines.join('\n');

// 4. 按「### 第 N 组」切片，每组包一层避免分页截断
const chunks = body.split(/\n(?=### 第)/);
const parts = chunks.map((chunk) => {
  const html = marked.parse(chunk.trim(), { gfm: true, breaks: false });
  return chunk.trim().startsWith('### 第')
    ? `<section class="grp">${html}</section>`
    : html;
});
let content = parts.join('\n');

// 5. 首标题外移，交给页头
const h1 = content.match(/<h1[^>]*>([\s\S]*?)<\/h1>/);
const title = h1 ? h1[1] : '';
if (h1) content = content.replace(h1[0], '');

// 6. 章节分页：一、二、三、四 另起页
content = content.replace(/<h2([^>]*)>([\s\S]*?)<\/h2>/g, (full, attrs, text) => {
  const pb = /^[一二三四]、/.test(text.replace(/<[^>]+>/g, ''));
  return `<h2${attrs}${pb ? ' class="pb"' : ''}>${text}</h2>`;
});

// 7. 图片表格与宽表打标
content = content.replace(/<table>/g, '<table class="t">');
content = content.replace(/<table class="t">((?:(?!<\/table>)[\s\S])*?<img[\s\S]*?)<\/table>/g, '<table class="t gal">$1</table>');
content = content.replace(/(<table class="t">(?:(?!<\/table>)[\s\S])*?景别（画面高）[\s\S]*?)<\/table>/g, (full) =>
  full.replace('<table class="t">', '<table class="t wide">')
);

const esc = (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const metaRows = [
  ['文档类型', fm['文档类型']],
  ['项目关联', fm['项目关联']],
  ['创建', fm['创建']],
  ['更新', fm['更新']],
  ['状态', fm['状态']],
].filter(([, v]) => v);

const css = `
@page { size: A4; margin: 16mm 15mm 18mm; }
* { box-sizing: border-box; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body {
  margin: 0;
  font-family: "PingFang SC", "Hiragino Sans GB", "Songti SC", "Noto Sans CJK SC", sans-serif;
  font-size: 10.2pt; line-height: 1.75; color: #1f1f1f;
  text-align: justify; word-break: break-word;
}
.doc-head { margin-bottom: 9mm; padding-bottom: 5mm; border-bottom: 2px solid #1a1a1a; }
.kicker { font-size: 8pt; letter-spacing: .28em; color: #8a8a8a; margin-bottom: 3mm; }
.doc-head h1 { font-size: 21pt; line-height: 1.35; font-weight: 700; margin: 0 0 4mm; letter-spacing: .01em; }
.meta { display: flex; flex-wrap: wrap; gap: 0 6mm; font-size: 8.4pt; color: #666; }
.meta span { white-space: nowrap; }
.meta b { font-weight: 500; color: #333; }
h2 {
  font-size: 15pt; font-weight: 700; margin: 9mm 0 4mm; padding-bottom: 2.4mm;
  border-bottom: 1.2px solid #c9c9c9; letter-spacing: .02em;
}
h2.pb { break-before: page; margin-top: 0; }
h2:first-of-type { margin-top: 0; break-before: auto; }
h3 {
  font-size: 11.4pt; font-weight: 700; margin: 7mm 0 2.5mm;
  padding-left: 2.6mm; border-left: 3px solid #1a1a1a; break-after: avoid;
}
p { margin: 0 0 2.6mm; }
strong { font-weight: 600; }
ul, ol { margin: 0 0 3mm; padding-left: 5.5mm; }
li { margin-bottom: 1.2mm; }
hr { border: 0; border-top: 1px solid #e2e2e2; margin: 5mm 0; }
table {
  width: 100%; border-collapse: collapse; margin: 3mm 0 4.5mm;
  font-size: 8.8pt; line-height: 1.6; text-align: left;
}
th, td { border: .6px solid #dcdcdc; padding: 1.8mm 2.2mm; vertical-align: top; }
thead { display: table-header-group; }
th { background: #f4f4f2; font-weight: 600; color: #222; }
tbody tr:nth-child(even) td { background: #fbfbfa; }
tr { break-inside: avoid; }
table.gal { border: 0; table-layout: fixed; margin: 2mm 0 4mm; }
table.gal thead { display: none; }
table.gal td {
  border: .6px solid #e6e6e6; padding: 3.5mm 2.5mm 3mm; text-align: center;
  font-size: 7.8pt; line-height: 1.5; color: #4a4a4a; background: #fff;
}
table.gal tbody tr:nth-child(even) td { background: #fff; }
table.gal img {
  display: block; margin: 0 auto 2.4mm; max-width: 100%; max-height: 45mm; width: auto;
}
table.wide { font-size: 7.4pt; line-height: 1.5; }
table.wide th, table.wide td { padding: 1.4mm 1.5mm; }
section.grp { break-inside: avoid; margin-bottom: 6mm; }
section.grp h3 { margin-top: 0; }
`;

const html = `<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>${esc(title)}</title>
<style>${css}</style></head>
<body>
<header class="doc-head">
  <div class="kicker">P O R T R A I T &nbsp; P L A N</div>
  <h1>${esc(title)}</h1>
  <div class="meta">${metaRows.map(([k, v]) => `<span>${k} <b>${esc(v)}</b></span>`).join('')}</div>
</header>
${content}
</body></html>`;

writeFileSync(out, html, 'utf8');
if (missing.length) console.warn('缺图 ' + missing.length + ' 张: ' + missing.slice(0, 3).join(', '));
console.log('HTML 已生成:', out);
