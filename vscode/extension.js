const vscode = require('vscode');
const { LanguageClient, TransportKind } = require('vscode-languageclient/node');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');

const PYTHON = 'C:\\Users\\Lq\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe';
const ECL_HOME = 'C:\\Users\\Lq\\Desktop\\myprojects\\ecl';

let client = null;

/** 执行 ecl.py dump，返回输出文本 */
function runDump(fsPath, mode /* 'pretty' | 'flat' | 'raw' */) {
    return new Promise((resolve, reject) => {
        const args = [path.join(ECL_HOME, 'ecl.py'), 'dump', fsPath];
        if (mode === 'pretty') args.push('--pretty');
        else if (mode === 'flat') args.push('--flat');

        let out = '';
        let err = '';
        const p = spawn(PYTHON, args);
        p.stdout.on('data', d => out += d.toString());
        p.stderr.on('data', d => err += d.toString());
        p.on('error', reject);
        p.on('close', code => {
            if (code !== 0) {
                // 优先用 stderr；没有就退回 stdout 或退出码
                reject(new Error(err.trim() || out.trim() || `ecl.py dump 失败，退出码 ${code}`));
            } else {
                resolve(out);
            }
        });
    });
}

// ---------- 轻量 TextMate 子集引擎（只支持 match 规则） ----------
let eclcRules = null;

function loadEclcRules() {
    if (eclcRules) return eclcRules;
    const grammarPath = path.join(__dirname, 'syntaxes', 'eclc.tmLanguage.json');
    const grammar = JSON.parse(fs.readFileSync(grammarPath, 'utf8'));

    const rules = [];
    function collect(rule) {
        if (!rule) return;
        if (rule.patterns) {
            for (const p of rule.patterns) collect(p);
            return;
        }
        if (rule.match && rule.name) {
            rules.push({
                name: rule.name,
                regex: new RegExp(rule.match, 'g')
            });
        }
    }
    for (const inc of grammar.patterns) {
        if (inc.include) {
            const key = inc.include.replace(/^#/, '');
            collect(grammar.repository[key]);
        }
    }
    eclcRules = rules;
    return rules;
}

function escapeHtml(s) {
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/** 按 grammar 规则对单行做高亮，返回 HTML */
function highlightLine(line) {
    const rules = loadEclcRules();

    // 收集所有候选 token：{start, end, name}
    const tokens = [];
    for (const rule of rules) {
        rule.regex.lastIndex = 0;
        let m;
        while ((m = rule.regex.exec(line)) !== null) {
            if (m[0].length === 0) { rule.regex.lastIndex++; continue; }
            tokens.push({ start: m.index, end: m.index + m[0].length, name: rule.name });
        }
    }

    // 按起始位置排序；同位置时取更长匹配
    tokens.sort((a, b) => a.start - b.start || (b.end - b.start) - (a.end - a.start));

    // 消除重叠：保留先出现且不重叠的
    const chosen = [];
    let cursor = 0;
    for (const t of tokens) {
        if (t.start < cursor) continue;
        chosen.push(t);
        cursor = t.end;
    }

    // 拼 HTML
    let html = '';
    let pos = 0;
    for (const t of chosen) {
        if (t.start > pos) html += escapeHtml(line.slice(pos, t.start));
        const cls = t.name.replace(/[^a-zA-Z0-9_-]/g, '-');
        html += `<span class="${cls}">${escapeHtml(line.slice(t.start, t.end))}</span>`;
        pos = t.end;
    }
    if (pos < line.length) html += escapeHtml(line.slice(pos));
    return html;
}

function highlightEclc(text) {
    return text.split(/\r?\n/).map(highlightLine).join('\n');
}

/** 只读自定义编辑器：打开 .eclc 即自动反汇编为 pretty 视图 */
class EclcViewerProvider {
    openCustomDocument(uri) {
        return {
            uri,
            dispose() { /* 无需释放 */ }
        };
    }

    async resolveCustomEditor(document, webviewPanel) {
        webviewPanel.webview.options = { enableScripts: false };

        let content;
        let isError = false;
        try {
            content = await runDump(document.uri.fsPath, 'pretty');
        } catch (e) {
            const msg = e.message || '';

            // 匹配：缓存版本 6 不匹配当前 IR_VERSION 7
            const m = msg.match(/缓存版本\s*(\d+)\s*不匹配当前\s*IR_VERSION\s*(\d+)/);
            if (m) {
                content = `该 .eclc 由旧版本编译器生成（版本 ${m[1]}），当前为版本 ${m[2]}，请重新编译源文件。`;
            } else if (/EclcFormatError/.test(msg)) {
                content = `该 .eclc 文件格式错误或已损坏：\n${msg}`;
            } else {
                content = `反汇编失败：${msg}`;
            }
            isError = true;
        }

        const bodyHtml = isError ? escapeHtml(content) : highlightEclc(content);

        webviewPanel.webview.html = `<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<style>
  body {
    font-family: "JetBrains Mono", Consolas, "Microsoft YaHei", monospace;
    font-size: var(--vscode-editor-font-size, 13px);
    line-height: 1.5;
    font-variant-ligatures: none;
    padding: 1rem;
    white-space: pre;
    color: var(--vscode-editor-foreground);
    background: var(--vscode-editor-background);
  }
  ${isError ? `.error-msg { color: var(--vscode-errorForeground, #f44747); }` : ''}
  .keyword-control-opcode-eclc { color: var(--vscode-terminal-ansiBlue, #569cd6); }
  .keyword-other-version-eclc { color: var(--vscode-terminal-ansiMagenta, #c586c0); }
  .constant-other-flag-eclc { color: var(--vscode-terminal-ansiCyan, #4ec9b0); }
  .comment-line-number-sign-eclc { color: var(--vscode-editorLineNumber-foreground, #6a9955); font-style: italic; }
  .entity-name-section-eclc { color: var(--vscode-terminal-ansiYellow, #dcdcaa); font-weight: bold; }
  .entity-name-tag-index-eclc { color: var(--vscode-terminal-ansiBrightBlack, #808080); }
  .entity-name-tag-eclc { color: var(--vscode-terminal-ansiGreen, #4ec9b0); }
  .variable-other-register-eclc { color: var(--vscode-terminal-ansiBrightCyan, #9cdcfe); }
  .constant-language-null-eclc { color: var(--vscode-terminal-ansiRed, #f44747); }
  .support-function-marker-eclc { color: var(--vscode-terminal-ansiYellow, #dcdcaa); }
  .constant-numeric-hex-eclc,
  .constant-numeric-float-eclc,
  .constant-numeric-eclc { color: var(--vscode-terminal-ansiGreen, #b5cea8); }
  .string-quoted-single-eclc,
  .string-quoted-double-eclc { color: var(--vscode-terminal-ansiRed, #ce9178); }
  .invalid-deprecated-code-placeholder-eclc { color: var(--vscode-errorForeground, #f44747); }
</style>
</head>
<body${isError ? ' class="error-msg"' : ''}>${bodyHtml}</body>
</html>`;
    }
}

function activate(context) {

    // ---------- LSP（补全/诊断，勿删） ----------
    const serverOptions = {
        command: PYTHON,
        args: [path.join(ECL_HOME, 'ecl_lsp.py'), '--stdio'],
        transport: TransportKind.stdio
    };
    const clientOptions = { documentSelector: [{ language: 'ecl' }] };
    client = new LanguageClient('eclLSP', 'ECL Language Server', serverOptions, clientOptions);
    client.start();
    context.subscriptions.push(client);

    // ---------- 注册只读自定义编辑器（.eclc 双击自动转换） ----------
    context.subscriptions.push(
        vscode.window.registerCustomEditorProvider(
            'ecl.eclcViewer',
            new EclcViewerProvider(),
            { webviewOptions: { retainContextWhenHidden: true } }
        )
    );

    // ---------- 运行当前文件（右上角播放键 / Ctrl+F5 / 右键） ----------
    context.subscriptions.push(vscode.commands.registerCommand('ecl.run', async () => {
        const editor = vscode.window.activeTextEditor;
        if (!editor || editor.document.languageId !== 'ecl') return;
        await editor.document.save();
        const file = editor.document.fileName;
        const terminal = vscode.window.createTerminal('ECL');
        terminal.show();
        terminal.sendText(`& "${PYTHON}" "${path.join(ECL_HOME, 'ecl.py')}" run "${file}"`);
    }));

    // ---------- AOT 编译当前文件并执行 ----------
    context.subscriptions.push(vscode.commands.registerCommand('ecl.compile', async () => {
        const editor = vscode.window.activeTextEditor;
        if (!editor || editor.document.languageId !== 'ecl') return;
        await editor.document.save();
        const file = editor.document.fileName;

        const target = await vscode.window.showQuickPick(
            ['exe', 'dll', 'asm'],
            { placeHolder: 'AOT 编译目标' }
        );
        if (!target) return;

        const terminal = vscode.window.createTerminal('ECL');
        terminal.show();
        const ecl_py = path.join(ECL_HOME, 'ecl.py');

        if (target === 'exe') {
            const exe = file.slice(0, -4) + '.exe';
            terminal.sendText(
                `& "${PYTHON}" "${ecl_py}" compile "${file}" --target exe; ` +
                `if ($LASTEXITCODE -eq 0) { & "${exe}" }`
            );
        } else if (target === 'asm') {
            terminal.sendText(`& "${PYTHON}" "${ecl_py}" compile "${file}" --target asm`);
        } else {
            terminal.sendText(`& "${PYTHON}" "${ecl_py}" compile "${file}" --target dll`);
        }
    }));

    // ---------- 手动查看 .eclc 结构（pretty / flat / raw，保留原行为） ----------
    context.subscriptions.push(vscode.commands.registerCommand('ecl.dump', async (uri) => {
        if (!uri) uri = vscode.window.activeTextEditor?.document.uri;
        if (!uri || !uri.fsPath.endsWith('.eclc')) {
            vscode.window.showWarningMessage('请选中一个 .eclc 文件');
            return;
        }

        const mode = await vscode.window.showQuickPick(
            [
                { label: 'pretty', description: '缩进版，占位符显示编号区间（推荐）' },
                { label: 'flat', description: '编号版，一行一条（可往返重建）' },
                { label: 'raw', description: '原始嵌套' }
            ],
            { placeHolder: '选择 dump 格式' }
        );
        if (!mode) return;

        let out;
        try {
            out = await runDump(uri.fsPath, mode.label);
        } catch (e) {
            const msg = e.message || '';
            const m = msg.match(/缓存版本\s*(\d+)\s*不匹配当前\s*IR_VERSION\s*(\d+)/);
            if (m) {
                vscode.window.showErrorMessage(`该 .eclc 由旧版本编译器生成（版本 ${m[1]}），当前为版本 ${m[2]}，请重新编译源文件。`);
            } else {
                vscode.window.showErrorMessage(`反汇编失败：${msg}`);
            }
            return;
        }
        const doc = await vscode.workspace.openTextDocument({
            content: out, language: 'eclc'
        });
        vscode.window.showTextDocument(doc, { preview: true });
    }));
}

function deactivate() {
    if (client) return client.stop();
    return undefined;
}

module.exports = { activate, deactivate };