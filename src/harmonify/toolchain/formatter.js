// Formats a project's ArkTS the way DevEco Studio shows it: one statement and one attribute per line, 2 spaces,
// lines within 120 columns. Line breaks are chosen from the syntax tree of the SDK's own ArkTS parser and the
// spacing is its TypeScript formatter's; a file is rewritten only when its syntax tree stays the same.
// node formatter.js <ets-loader> <app> <kept>: formats every .ets under <app>, each rewritten file's original
//   saved under <kept> first. Prints {"formatted": [file...], "left": [[file, why]...]}.
// node formatter.js <ets-loader> <app> <kept> <file>:<line>...: joins each named line of a formatted file to the
//   line before it, where the file stays the same code as its original. Prints {"joined": [file...]}.
'use strict';
const fs = require('fs'), path = require('path');
const [, , loader, app, kept, ...joins] = process.argv;
const ts = require(path.join(loader, 'node_modules', 'typescript'));
const ets = ts.parseConfigFileTextToJson('tsconfig.json', fs.readFileSync(path.join(loader, 'tsconfig.json'), 'utf8'))
  .config.compilerOptions.ets;
const K = ts.SyntaxKind, WIDTH = 120, TEMP = '.formatting';
const SKIP = ['oh_modules', 'node_modules', 'build', '.preview', '.hvigor', '.harmonify', '.git'];
const STYLE = {
  indentSize: 2, tabSize: 2, convertTabsToSpaces: true, newLineCharacter: '\n', indentStyle: ts.IndentStyle.Smart,
  trimTrailingWhitespace: true, insertSpaceAfterCommaDelimiter: true, insertSpaceAfterSemicolonInForStatements: true,
  insertSpaceBeforeAndAfterBinaryOperators: true, insertSpaceAfterKeywordsInControlFlowStatements: true,
  insertSpaceAfterFunctionKeywordForAnonymousFunctions: true,
  insertSpaceAfterOpeningAndBeforeClosingNonemptyBraces: true, insertSpaceAfterOpeningAndBeforeClosingEmptyBraces: false,
  semicolons: 'ignore',
};
const parse = text => ts.createSourceFile('a.ets', text, ts.ScriptTarget.Latest, true, ts.ScriptKind.ETS, { ets });
// a line ending inside a template string is a line feed to the language, whichever way the file spells it
const unix = text => text.replace(/\r\n/g, '\n');

function shape(sf) {  // every token and how they nest, without the blanks and comments between them
  const out = [];
  (function walk(n) {
    if (n.kind >= K.FirstJSDocNode && n.kind <= K.LastJSDocNode) return;
    const kids = n.getChildren(sf);
    if (!kids.length) out.push(n.kind + ':' + n.getText(sf));
    else { out.push(n.kind + '('); kids.forEach(walk); out.push(')'); }
  })(sf);
  return out.join('\u0001');
}
const same = (a, b) => !a.parseDiagnostics.length && !b.parseDiagnostics.length && shape(a) === shape(b);

const isCall = n => n.kind === K.CallExpression || n.kind === K.EtsComponentExpression;
const outermost = n => isCall(n) && !(n.parent.kind === K.PropertyAccessExpression && isCall(n.parent.parent));
function chain(sf, n) {  // the `.` after every call of the chain that ends at call `n`, and the call it starts from
  const dots = [];
  let root = n;
  for (let c = n; ;) {
    if (isCall(c)) { root = c; c = c.expression; }
    else if (c.kind === K.PropertyAccessExpression && isCall(c.expression)) {
      dots.push(ts.skipTrivia(sf.text, c.expression.end));
      c = c.expression;
    } else break;
  }
  return { dots, root };
}
// a UI component with its attributes: `Text(..).fontSize(..)`, or `Column() { .. }.width(..)`
const component = root => root.kind === K.EtsComponentExpression ||
  root.expression.kind === K.Identifier && /^[A-Z]/.test(root.expression.text);
const list = (sf, l) => l.length ? [...l.map(e => e.getStart(sf)), ts.skipTrivia(sf.text, l.end)] : [];
const HUGGED = [K.ArrowFunction, K.FunctionExpression, K.ObjectLiteralExpression, K.ArrayLiteralExpression];
const CHAINED = [K.AmpersandAmpersandToken, K.BarBarToken, K.PlusToken, K.QuestionQuestionToken];
function operands(sf, n, out = []) {
  if (n.left.kind === K.BinaryExpression && n.left.operatorToken.kind === n.operatorToken.kind) operands(sf, n.left, out);
  out.push(n.right.getStart(sf));
  return out;
}
const decorators = n => (n.modifiers || []).filter(m => m.kind === K.Decorator);
const BODIED = [K.StructDeclaration, K.ClassDeclaration, K.FunctionDeclaration, K.InterfaceDeclaration,
  K.EnumDeclaration, K.MethodDeclaration, K.Constructor, K.GetAccessor, K.SetAccessor];

// where a new line starts whatever the width: 1 for a line break, 2 for an empty line before
function always(sf, n, at) {
  const members = [K.ObjectLiteralExpression, K.TypeLiteral, K.EnumDeclaration].includes(n.kind) ? null : n.members;
  for (const all of [n.statements, n.clauses, members]) {
    const l = (all || []).filter(e => !e.virtual);  // a struct's constructor is the parser's, not in the text
    if (!l.length) continue;
    l.forEach((e, i) => {
      const spaced = i && (n.kind === K.SourceFile ? BODIED.includes(e.kind) || BODIED.includes(l[i - 1].kind)
        : all === members && BODIED.includes(e.kind));
      const comments = ts.getLeadingCommentRanges(sf.text, e.pos);
      at.set(comments ? comments[0].pos : e.getStart(sf), spaced ? 2 : 1);
      if (comments) at.set(e.getStart(sf), 1);
    });
    if (![K.SourceFile, K.CaseClause, K.DefaultClause].includes(n.kind)) at.set(ts.skipTrivia(sf.text, all.end), 1);
  }
  if ([K.StructDeclaration, K.ClassDeclaration, K.FunctionDeclaration, K.MethodDeclaration].includes(n.kind)) {
    for (const d of decorators(n)) at.set(ts.skipTrivia(sf.text, d.end), 1);
  }
  if (outermost(n) && n.parent.kind === K.ExpressionStatement) {
    const { dots, root } = chain(sf, n);
    if (component(root)) for (const d of dots) at.set(d, 1);
  }
  if (n.kind === K.IfStatement && n.elseStatement && n.thenStatement.kind !== K.Block) {  // `if (a) b(); else c();`
    at.set(n.thenStatement.getStart(sf), 1);
    at.set(n.getChildren(sf).find(c => c.kind === K.ElseKeyword).getStart(sf), 1);
    if (![K.Block, K.IfStatement].includes(n.elseStatement.kind)) at.set(n.elseStatement.getStart(sf), 1);
  }
}
// what may break when its line is too long, the outer construct first
function whenLong(sf, n) {
  if (isCall(n) || n.kind === K.NewExpression) {
    const args = n.arguments || [];
    return [outermost(n) ? chain(sf, n).dots : [],
      args.length && HUGGED.includes(args[args.length - 1].kind) ? [] : list(sf, args)];
  }
  if (n.kind === K.ObjectLiteralExpression) return [list(sf, n.properties)];
  if ([K.ArrayLiteralExpression, K.NamedImports, K.NamedExports].includes(n.kind)) return [list(sf, n.elements)];
  if (n.kind === K.TypeLiteral || n.kind === K.EnumDeclaration) return [list(sf, n.members)];
  // `x => ..` has no `)` to break before, and the compiler allows no line break before its `=>`
  if (n.parameters && sf.text[ts.skipTrivia(sf.text, n.parameters.end)] === ')') return [list(sf, n.parameters)];
  if (n.kind === K.BinaryExpression && CHAINED.includes(n.operatorToken.kind) &&
    !(n.parent.kind === K.BinaryExpression && n.parent.operatorToken.kind === n.operatorToken.kind)) {
    return [operands(sf, n)];
  }
  if (n.kind === K.ConditionalExpression) return [[n.whenTrue.getStart(sf), n.whenFalse.getStart(sf)]];
  if (n.kind === K.IfStatement && n.thenStatement.kind !== K.Block) return [[n.thenStatement.getStart(sf)]];
  return [];
}
// after an `=`, only when nothing in its line could break; a long text or a function gains nothing from it
const WHOLE = [...HUGGED, K.StringLiteral, K.NoSubstitutionTemplateLiteral, K.TemplateExpression];
function lastResort(sf, n) {
  const assigns = n.kind === K.BinaryExpression && n.operatorToken.kind >= K.FirstAssignment &&
    n.operatorToken.kind <= K.LastAssignment;
  const value = n.kind === K.VariableDeclaration || n.kind === K.PropertyDeclaration ? n.initializer
    : assigns ? n.right : null;
  return value && !WHOLE.includes(value.kind) ? [[value.getStart(sf)]] : [];
}

function blanksBefore(text, pos) {  // the start of the blanks before pos, and how many line breaks they follow
  let i = pos;
  while (i > 0 && (text[i - 1] === ' ' || text[i - 1] === '\t')) i--;
  if (i === 0) return [i, 2];
  if (text[i - 1] !== '\n') return [i, 0];
  let j = i - 1;
  while (j > 0 && (text[j - 1] === ' ' || text[j - 1] === '\t')) j--;
  return [i, j === 0 || text[j - 1] === '\n' || text[j - 1] === '{' ? 2 : 1];
}
function insert(text, at) {
  let n = 0;
  for (const pos of [...at.keys()].sort((a, b) => b - a)) {
    if (text.startsWith('=>', pos)) continue;
    const [start, have] = blanksBefore(text, pos);
    if (have >= at.get(pos)) continue;
    text = text.slice(0, have ? pos : start) + '\n'.repeat(at.get(pos) - have) + text.slice(pos);
    n++;
  }
  return [text, n];
}

function indent(text) {
  let sf = parse(text);
  // the parser adds a `readonly` that is not in the text to every @Param, and the formatter stops on it
  (function real(n) {
    if (n.modifiers && n.modifiers.some(m => m.virtual)) {
      const own = n.modifiers.filter(m => !m.virtual);
      if (!own.length) n.modifiers = undefined;
      else { n.modifiers.length = 0; n.modifiers.push(...own); n.modifiers.end = own[own.length - 1].end; }
    }
    ts.forEachChild(n, real);
  })(sf);
  const context = ts.formatting.getFormatContext(STYLE, { getNewLine: () => '\n' });
  text = ts.textChanges.applyChanges(text, ts.formatting.formatDocument(sf, context));
  // two places the formatter indents a level too far: the line after a struct's or function's decorators, and the
  // attributes after a component's `}`
  sf = parse(text);
  const lines = text.split('\n'), back = new Array(lines.length).fill(0);
  const line = pos => sf.getLineAndCharacterOfPosition(pos).line;
  const depth = l => lines[l].length - lines[l].trimStart().length;
  (function walk(n) {
    const decs = n.kind === K.StructDeclaration || n.kind === K.FunctionDeclaration ? decorators(n) : [];
    if (decs.length) {
      const l = line(ts.skipTrivia(text, decs[decs.length - 1].end));
      back[l] += Math.max(0, depth(l) - depth(line(n.getStart(sf))));
    }
    if (outermost(n)) {
      const { dots, root } = chain(sf, n);
      const first = dots.length && root.kind === K.EtsComponentExpression && root.body ? line(dots[dots.length - 1]) : -1;
      if (first > line(root.end - 1)) {
        const by = Math.max(0, depth(first) - depth(line(root.end - 1)));
        for (let l = first; l <= line(n.end); l++) back[l] += by;
      }
    }
    ts.forEachChild(n, walk);
  })(sf);
  const starts = sf.getLineStarts();
  return lines.map((l, i) => {
    const token = back[i] && ts.getTokenAtPosition(sf, starts[i]);
    return token && token.getStart(sf) >= starts[i] ? l.slice(Math.min(back[i], depth(i))) : l;  // never in a string
  }).join('\n');
}

function format(text) {
  let sf = parse(text), at = new Map();
  (function walk(n) { always(sf, n, at); ts.forEachChild(n, walk); })(sf);
  text = indent(insert(text, at)[0]);
  for (let round = 0; round < 50; round++) {  // each round breaks the outermost construct of every long line
    sf = parse(text);
    const starts = sf.getLineStarts(), long = new Set();
    starts.forEach((s, i) => { if ((i + 1 < starts.length ? starts[i + 1] - 1 : text.length) - s > WIDTH) long.add(i); });
    at = new Map();
    const claim = groups => {
      for (const group of groups) {
        const open = group.filter(p => !blanksBefore(text, p)[1]);
        const hit = open.map(p => sf.getLineAndCharacterOfPosition(p).line).filter(l => long.has(l));
        if (hit.length) { open.forEach(p => at.set(p, 1)); hit.forEach(l => long.delete(l)); }
      }
    };
    (function walk(n) { claim(whenLong(sf, n)); ts.forEachChild(n, walk); claim(lastResort(sf, n)); })(sf);
    const [next, n] = insert(text, at);
    if (!n) break;
    text = indent(next);
  }
  return text.replace(/\n*$/, '\n');
}

function files(dir, found = []) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (SKIP.includes(e.name) || e.isSymbolicLink()) continue;
    if (e.isDirectory()) files(p, found); else if (e.isFile() && e.name.endsWith('.ets')) found.push(p);
  }
  return found;
}
function write(file, text) {  // whole or not at all: a stopped run never leaves half a file
  fs.rmSync(file + TEMP, { force: true });  // a killed run's, or a link put there: removed itself, never written through
  fs.writeFileSync(file + TEMP, text, { flag: 'wx' });
  fs.renameSync(file + TEMP, file);
}
const original = rel => path.join(kept, rel);

function formatAll() {
  const out = { formatted: [], left: [] };
  for (const file of files(app)) {
    const rel = path.relative(app, file).split(path.sep).join('/');
    try {
      const bytes = fs.readFileSync(file), before = bytes.toString('utf8');
      if (!Buffer.from(before, 'utf8').equals(bytes)) { out.left.push([rel, 'not UTF-8']); continue; }
      const a = parse(unix(before));
      if (a.parseDiagnostics.length) { out.left.push([rel, 'not valid ArkTS']); continue; }
      const plain = format(unix(before));
      // the file keeps its own line endings: DevEco Studio on Windows saves CRLF, and a diff shows every changed one
      const windows = before.split('\r\n').length - 1, crlf = windows > before.split('\n').length - 1 - windows;
      const after = crlf ? plain.replace(/\n/g, '\r\n') : plain;
      if (after === before) continue;
      if (!same(a, parse(plain))) { out.left.push([rel, 'formatting would change the code']); continue; }
      fs.mkdirSync(path.dirname(original(rel)), { recursive: true });
      write(original(rel), bytes);  // whole before the file changes: what is saved is what a stop puts back
      write(file, after);
      out.formatted.push(rel);
    } catch (e) { out.left.push([rel, String(e && e.message || e).split('\n')[0]]); }
  }
  return out;
}

function joinLines() {
  const lines = new Map();
  for (const j of joins) {
    const i = j.lastIndexOf(':'), rel = j.slice(0, i);
    lines.set(rel, [...(lines.get(rel) || []), Number(j.slice(i + 1))]);
  }
  const joined = [];
  for (const [rel, numbers] of lines) {
    try {
      const file = path.join(app, rel), text = fs.readFileSync(file, 'utf8').split('\n');
      for (const n of [...new Set(numbers)].sort((a, b) => b - a)) {
        if (n < 2 || n > text.length) continue;
        text.splice(n - 2, 2, text[n - 2].trimEnd() + ' ' + text[n - 1].trimStart());
      }
      const after = text.join('\n');
      if (!same(parse(unix(fs.readFileSync(original(rel), 'utf8'))), parse(unix(after)))) continue;
      write(file, after);
      joined.push(rel);
    } catch (e) { /* not joined: the caller puts the original back */ }
  }
  return { joined };
}

console.log(JSON.stringify(joins.length ? joinLines() : formatAll()));
