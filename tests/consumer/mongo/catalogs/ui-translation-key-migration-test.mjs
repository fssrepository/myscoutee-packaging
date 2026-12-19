import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const root = pathToFileURL(resolve(process.env.MYSCOUTEE_PACKAGING_PROJECT_ROOT ?? process.cwd()) + '/');
const read = path => fs.readFileSync(new URL(path, root), 'utf8');
const testCase = JSON.parse(read('config/packaging/tests/ui-translation.json'));
const catalog = JSON.parse(read('server/docker/conf/mongodb/myscoutee_db/i18n_messages.json'));
for (const lang of testCase.languages) {
    const keys = catalog.filter(row => row.lang === lang).map(row => row.key);
    assert.ok(keys.includes(testCase.requiredTargetKey), lang);
    assert.equal(new Set(keys).size, keys.length, 'duplicate translation in ' + lang);
}
console.log('PASS: localized UI keys are present and unique.');
