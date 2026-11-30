const { writeFileSync } = require('node:fs');
const { basename, resolve } = require('node:path');

// 不从测试输出猜计数；使用 Node 24 的全局汇总事件。
module.exports = async function* (events) {
    const verbose = process.env.AIONSHOME_TEST_VERBOSE === '1';
    const stderr = new Map();
    for await (const { type, data } of events) {
        const file = data.file && resolve(data.file);
        if (!verbose && type === 'test:stderr' && file) {
            stderr.set(file, ((stderr.get(file) || '') + data.message).slice(-4096));
        } else if (!verbose && type === 'test:fail') {
            const error = data.details.error;
            if (data.todo || error.failureType === 'subtestsFailed') continue;
            const cause = error.cause ?? error;
            const where = file ? basename(file) + ':' + data.line : '';
            const message = (cause.stack ?? String(cause)).split(/\r?\n/).slice(0, 8).join('\n');
            yield 'FAIL: ' + data.name + ' (' + where + ')\n' + message + '\n';
            if (error.exitCode != null && stderr.has(file)) {
                const lines = stderr.get(file).trim().split(/\r?\n/);
                const diagnostic = lines.slice(-20).filter(line => /\b(?:\w*Error|Exception):/.test(line)).at(-1);
                yield (diagnostic || lines.at(-1)) + '\n';
            }
        } else if (type === 'test:summary') {
            if (file) {
                stderr.delete(file);
            } else {
                const { passed, failed, cancelled, skipped, todo } = data.counts;
                writeFileSync(process.env.AIONSHOME_TEST_REPORT, JSON.stringify({
                    passed, failed: failed + cancelled, skipped: skipped + todo
                }));
            }
        }
    }
};
