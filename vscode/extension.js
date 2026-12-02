const vscode = require('vscode');
const { LanguageClient, TransportKind } = require('vscode-languageclient/node');
const { spawn } = require('child_process');
const path = require('path');

const PYTHON = 'C:\\Users\\Lq\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe';
const ECL_HOME = 'C:\\Users\\Lq\\Desktop\\myprojects\\ecl';

let client = null;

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

    // ---------- 运行当前文件（右上角播放键 / Ctrl+F5 / 右键） ----------
    context.subscriptions.push(vscode.commands.registerCommand('ecl.run', async () => {
        const editor = vscode.window.activeTextEditor;
        if (!editor || editor.document.languageId !== 'ecl') return;
        await editor.document.save();  // 先存盘再跑，避免跑旧内容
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

        // 选编译目标
        const target = await vscode.window.showQuickPick(
            ['exe', 'dll', 'asm'],
            { placeHolder: 'AOT 编译目标' }
        );
        if (!target) return;

        const terminal = vscode.window.createTerminal('ECL');
        terminal.show();
        const ecl_py = path.join(ECL_HOME, 'ecl.py');

        if (target === 'exe') {
            // 编译成功后才运行生成的 exe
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

    // ---------- 查看 .eclc 结构（dump：pretty / flat / raw） ----------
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

        const args = [path.join(ECL_HOME, 'ecl.py'), 'dump', uri.fsPath];
        if (mode.label === 'pretty') args.push('--pretty');
        else if (mode.label === 'flat') args.push('--flat');

        let out = '';
        const p = spawn(PYTHON, args);
        p.stdout.on('data', d => out += d.toString());
        p.stderr.on('data', d => out += d.toString());
        p.on('close', async (code) => {
            if (code !== 0 && !out) {
                vscode.window.showErrorMessage(`ecl.py dump 失败，退出码 ${code}`);
                return;
            }
            const doc = await vscode.workspace.openTextDocument({
                content: out, language: 'eclc'
            });
            vscode.window.showTextDocument(doc, { preview: true });
        });
    }));
}

function deactivate() {
    if (client) return client.stop();
    return undefined;
}

module.exports = { activate, deactivate };
