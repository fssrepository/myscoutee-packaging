"""Emit a mongosh test against a previous Git tag and the current release inputs."""
import json
import os
from pathlib import Path
import subprocess
import sys

root = Path(os.environ.get('MYSCOUTEE_PACKAGING_PROJECT_ROOT', Path.cwd()))
baseline, mode = sys.argv[1:]
if mode not in ('myscoutee_db', 'demo_db'):
    sys.exit('Expected myscoutee_db or demo_db')
seeds = Path('server/docker/conf/mongodb')
scripts = root / 'build/scripts'
migrations = root / 'config/packaging/migrations'
selection = (scripts / 'release-system-seeds.json').read_text()
files = {str(f.relative_to(migrations)): f.read_text() for f in migrations.rglob('*')
         if f.suffix in ('.js', '.json')}
files['release-system-seeds.json'] = selection
for name in ['run-data-migrations.js', 'sync-release-system-seeds.js']:
    files[name] = (scripts / name).read_text()
print('const sources = ' + json.dumps(files, ensure_ascii=False) + ';')
names = {r['collection'] for r in json.loads(selection)}
names.update('deploymentConfigurations users assets activityMembers events chats chatAccess contactChatAccess helpCenterGuideFields helpCenterRevisions userNotifications'.split())
paths = set(subprocess.check_output(['git', 'ls-tree', '-r', '--name-only', 'refs/tags/' + baseline,
                                     str(seeds)], cwd=root, text=True).splitlines())
for side in ('before', 'after'):
    print('const ' + side + ' = {};')
    for name in sorted(names | {'server-i18n'}):
        path = seeds / ('' if name == 'server-i18n' else mode) / (name + '.json')
        if side == 'before':
            if str(path) not in paths:
                continue
            content = subprocess.check_output(['git', 'show', 'refs/tags/' + baseline + ':' + str(path)], cwd=root)
        elif (root / path).exists():
            content = (root / path).read_bytes()
        else:
            continue
        rows = json.dumps(json.loads(content), ensure_ascii=False, separators=(',', ':'))
        # Match mongoimport's 64-bit timestamp, including its BSON type.
        options = ', {relaxed:false}' if name == 'i18n_bundles' else ''
        print(f'{side}["{name}"] = EJSON.parse({json.dumps(rows, ensure_ascii=False)}{options});')
print(r"""
const io = require('fs');
const work = io.mkdtempSync('/tmp/qa-upgrade-');
const original = db;
const target = db.getSiblingDB('qa_upgrade_' + new ObjectId().toHexString());
const failures = {};
function compare(name, expected, actual) {
    if (require('util').isDeepStrictEqual(expected, actual)) return;
    failures[name] = (failures[name] || 0) + 1;
    if (expected && actual && typeof expected === 'object' && typeof actual === 'object'
        && !Array.isArray(actual) && name.split('.').length < 4) {
        for (const key of new Set([...Object.keys(expected), ...Object.keys(actual)]))
            compare(name + '.' + key, expected[key], actual[key]);
    }
}
try {
    db = target;
    for (const [file, contents] of Object.entries(sources)) {
        io.mkdirSync(path.dirname(work + '/' + file), {recursive: true});
        io.writeFileSync(work + '/' + file, contents);
    }
    process.env.MYSCOUTEE_MIGRATION_DIRECTORY = work;
    process.env.MYSCOUTEE_MIGRATION_SEED_DIRECTORY = work;
    for (const [name, rows] of Object.entries(after))
        io.writeFileSync(work + '/' + name + '.json', EJSON.stringify(rows));
    for (const side of [before, after]) {
        side.i18n_messages.push(...side['server-i18n']);
        delete side['server-i18n'];
    }
    for (const [name, rows] of Object.entries(before)) {
        if (rows.length) db.getCollection(name).insertMany(rows);
    }
    db.i18n_messages.createIndex({key:1,lang:1}, {unique:true});
    db.helpCenterGuideFields.createIndex({screenKey:1,id:1}, {unique:true});
    db.chats.createIndex({ownerUserId:1,dateIso:-1}, {name:'chat_owner_date'});
    for (let i = 0; i < 2; i++) {
        load(work + '/run-data-migrations.js');
        load(work + '/sync-release-system-seeds.js');
    }
    if (db.getCollectionNames().includes('contactChatAccess')) throw Error('Legacy access collection retained');
    if (db.chats.getIndexes().some(row => row.name === 'chat_owner_date')) throw Error('Obsolete index retained');
    function normalize(name, rows) {
        const result = new Map();
        for (const row of rows) {
            if (name === 'helpCenterRevisions' && !row.active) continue;
            if (name === 'deploymentConfigurations') delete row.version;
            if (name === 'notificationRuleConfigs') {
                delete row.updatedDate;
                delete row.createdDate;
                if (row.runState && 'scheduleStartsAtIso' in row.runState) row.runState.scheduleStartsAtIso = '';
            }
            result.set(String(row._id), row);
        }
        return result;
    }
    for (const [name, rows] of Object.entries(after)) {
        const expected = normalize(name, rows);
        const actual = normalize(name, db.getCollection(name).find().toArray());
        for (const id of new Set([...expected.keys(), ...actual.keys()])) {
            compare(name, expected.get(id), actual.get(id));
        }
    }
    if (Object.keys(failures).length) throw Error('Upgrade differs from fresh import: ' + JSON.stringify(failures));
    print('PASS: upgraded data and active documents match fresh import after repeat.');
    // Rehearse an interruption before the receipt with operator edits in place.
    const fields = before.helpCenterGuideFields;
    const edited = fields.find(row => !after.helpCenterGuideFields.some(next => next._id === row._id));
    if (edited) {
        const custom = {...edited, order: 999};
        db.helpCenterGuideFields.insertOne(custom);
        const retired = before.helpCenterRevisions.find(row => row.active && row.documentType === 'explanation'
            && !after.helpCenterRevisions.some(next => next.active && row._id === next._id));
        if (retired) {
            const {baseGroupId = null, documentType, contextKey, lang} = retired;
            db.helpCenterRevisions.deleteMany({baseGroupId, documentType, contextKey, lang});
            db.helpCenterRevisions.insertOne({...retired, title: 'Operator guide'});
        }
        db.deploymentConfigurations.updateOne({}, {$set: {interfaceModeSwitchEnabled: false}});
        db.schemaMigrations.deleteOne({_id: after.deploymentConfigurations[0].schemaVersion});
        db.deploymentConfigurations.updateOne({}, {$set: {schemaVersion:before.deploymentConfigurations[0].schemaVersion}});
        load(work + '/run-data-migrations.js');
        if (!db.helpCenterGuideFields.findOne(custom) || db.deploymentConfigurations.findOne().interfaceModeSwitchEnabled
            || (retired && !db.helpCenterRevisions.findOne({_id: retired._id, active:true, title:'Operator guide'}))) {
            throw Error('Retry overwrote operator changes');
        }
        print('PASS: operator changes retained during retry.');
    }
} finally {
    db = original;
    target.dropDatabase();
    io.rmSync(work, {recursive:true,force:true});
}
""")
