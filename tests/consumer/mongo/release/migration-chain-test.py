#!/usr/bin/env python3
"""Emit the same isolated mongosh upgrade test for both packaged products."""
import json
import os
from pathlib import Path

root = Path(os.environ.get('MYSCOUTEE_PACKAGING_PROJECT_ROOT', Path.cwd()))
directory = root / 'config/packaging/migrations'
sources = {str(f.relative_to(directory)): f.read_text() for f in directory.rglob('*')
           if f.suffix in ('.js', '.json')}
print('const sources = ' + json.dumps(sources) + ';')
versions = sorted((f.parent.name for f in directory.glob('*/migrate.js')), key=lambda v: tuple(map(int, v.split('.'))))
print('const versions = ' + json.dumps(versions) + ';')
print('const runner = ' + json.dumps((root / 'build/scripts/run-data-migrations.js').read_text()) + ';')
print(r"""
const fs = require('fs');
const work = fs.mkdtempSync('/tmp/qa-migration-chain-');
const dbName = 'qa_migrations_' + new ObjectId().toHexString();
const target = db.getSiblingDB(dbName);
const original = db;
const key = {_id: 'deployment-configuration'};
const expected = JSON.parse(sources['1.6.0/seeds/runtime-indexes.json']).indexes;
const messages = JSON.parse(sources['1.6.0/seeds/server-i18n.json']);
const check = (ok, message) => {if (!ok) throw new Error(message);};
function run() {
    try { db = target; load(work + '/runner.js'); }
    finally { db = original; }
}
function rejected(message) {
    let error;
    try { run(); } catch (e) { error = e; }
    check(error, message);
}
function config() { return target.deploymentConfigurations.findOne(key); }
try {
    process.env.MYSCOUTEE_MIGRATION_DIRECTORY = work;
    fs.writeFileSync(work + '/runner.js', runner);
    for (const [file, contents] of Object.entries(sources)) {
        const name = work + '/' + file;
        fs.mkdirSync(path.dirname(name), {recursive: true});
        fs.writeFileSync(name, contents);
    }
    const custom = {...key, schemaVersion: 5, version: 12, branding: {productName: 'Retained operator'}};
    target.deploymentConfigurations.insertOne({...custom, schemaVersion: 4});
    rejected('unsupported source was accepted');
    check(config().schemaVersion === 4 && !target.schemaMigrations.findOne(), 'unsupported source changed');
    target.deploymentConfigurations.replaceOne(key, custom);
    target.schemaMigrations.insertOne({_id: '005-old', sha256: 'preserve'});
    fs.writeFileSync(work + '/005-old.js', 'throw Error("legacy script ran")');
    const existing = {...messages[0], _id:'custom', value:'Operator text'};
    target.i18n_messages.createIndex({key:1,lang:1}, {unique:true});
    target.i18n_messages.insertOne(existing);
    const last = expected[expected.length - 1];
    const collection = target.getCollection(last.collection);
    collection.createIndex({conflict: 1}, {name: last.options.name});
    rejected('conflicting index accepted');
    check(config().schemaVersion === '1.5.2' && !target.schemaMigrations.findOne({_id: '1.6.0'}),
        'version advanced after partial failure');
    collection.dropIndex(last.options.name);
    run();
    for (const item of expected) {
        const ix = target.getCollection(item.collection).getIndexes().find(i => i.name === item.options.name);
        check(ix && JSON.stringify(ix.key) === JSON.stringify(item.key), 'missing index ' + item.options.name);
    }
    check(target.i18n_messages.countDocuments({}) === messages.length, 'missing server messages');
    check(target.i18n_messages.findOne({_id:'custom'}).value === existing.value, 'operator text changed');
    const receipt = target.schemaMigrations.findOne({_id: '1.6.0'});
    check(receipt && receipt.sha256.length === 64 && receipt.seedSha256.length === 64, 'missing hashes');
    check(target.schemaMigrations.findOne({_id:'005-old'}).sha256 === 'preserve', 'old history changed');
    check(config().schemaVersion === versions.at(-1) && config().branding.productName === 'Retained operator'
          && config().version === 13 + versions.length, 'operator configuration mismatch');
    const before = EJSON.stringify(config());
    run();
    check(EJSON.stringify(config()) === before, 'repeat changed configuration');
    target.deploymentConfigurations.updateOne(key, {$set: {schemaVersion:'1.5.2'}});
    run();
    check(config().schemaVersion === versions.at(-1) &&
        EJSON.stringify(receipt) === EJSON.stringify(target.schemaMigrations.findOne({_id:'1.6.0'})),
        'interruption after receipt did not resume');
    for (const name of ['1.6.0/migrate.js','1.6.0/seeds/runtime-indexes.json','1.6.0/seeds/server-i18n.json']) {
        fs.appendFileSync(work + '/' + name, '\n');
        rejected('changed release input accepted');
        fs.writeFileSync(work + '/' + name, sources[name]);
    }
    target.schemaMigrations.deleteMany({});
    const fresh = EJSON.stringify(config());
    run();
    check(!target.schemaMigrations.findOne() && fresh === EJSON.stringify(config()), 'fresh import replayed');
    for (const v of ['1.10.0', '1.9.0']) {
        fs.mkdirSync(work + '/' + v);
        fs.writeFileSync(work + '/' + v + '/migrate.js', 'db.order.insertOne({v:"' + v + '"});');
    }
    run();
    check(target.order.find().toArray().map(row=>row.v).join(',') === '1.9.0,1.10.0',
        'release order is not numeric');
    print('PASS: baseline, interruption, upgrade, retained data, repeat, tamper rejection and version order.');
} finally {
    target.dropDatabase();
    fs.rmSync(work, {recursive:true,force:true});
}
""")
