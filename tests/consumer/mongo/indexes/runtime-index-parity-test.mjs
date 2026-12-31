#!/usr/bin/env node
import { pathToFileURL as _contractFileURL } from 'node:url';
import { resolve as _contractResolve } from 'node:path';
// Validate the complete existing Mongo index contract, then emit a disposable
// runtime test for the already-running deployment's authenticated mongosh.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const root = _contractFileURL(_contractResolve(process.env.MYSCOUTEE_PACKAGING_PROJECT_ROOT ?? process.cwd()) + '/');
const read = name => fs.readFileSync(new URL(name, root), 'utf8');
const mongo = 'server/docker/conf/mongodb/';
const init = read(mongo + 'db_init.js');
const policy = read(mongo + 'mongo-seed-policy.inc');
const migration = read('config/packaging/migrations/1.6.0/migrate.js');
const inputs = JSON.parse(read('config/packaging/migrations/1.6.0/seeds/runtime-indexes.json'));
const messages = JSON.parse(read('config/packaging/migrations/1.6.0/seeds/server-i18n.json'));
// Replay versioned caption changes without rewriting the signed 1.6.0 seed.
const upgraded = structuredClone(messages);
const releases = fs.readdirSync(new URL('config/packaging/migrations/', root))
  .filter(name => /^\d+\.\d+\.\d+$/.test(name)).sort((a,b) => a.localeCompare(b, 'en', {numeric:true}));
for (const version of releases) {
  const path = 'config/packaging/migrations/' + version + '/seeds/server-i18n-updates.json';
  if (!fs.existsSync(new URL(path, root))) continue;
  assert.ok(read('config/packaging/migrations/' + version + '/migrate.js').includes('server-i18n-updates.json'));
  for (const {key, lang, previous, value} of JSON.parse(read(path))) {
    const row = upgraded.find(item => item.key === key && item.lang === lang);
    assert.equal(row?.value, previous, 'Unexpected source translation: ' + key + '/' + lang);
    row.value = value;
  }
}
assert.deepEqual(upgraded, JSON.parse(read(mongo + 'server-i18n.json')), 'Server messages differ between upgrade and import');
const indexName = (key, options) => options?.name ?? Object.entries(key).flat().join('_');
const id = row => row.collection + '/' + row.options.name;
function definitions(source) {
  return [...source.matchAll(/(?:portalDb\.(\w+)|db\.getCollection\('([^']+)'\))\.createIndex\(([\s\S]*?)\);/g)]
    .map(match => {
      const [key, options] = JSON.parse(JSON.stringify(vm.runInNewContext('[' + match[3] + ']')));
      return { collection: match[1] || match[2], key, options: {name:indexName(key, options), ...options} };
    }).flatMap(row => {
      if (row.collection !== '${collection_name}') return [row];
      const names = source.match(/^\s*(mediaDeletionRetries(?:\|\w+)+)\)/m)?.[1].split('|');
      assert.ok(names?.length, 'Dynamic retry index has no collection selection');
      return names.map(collection => ({...row, collection}));
    });
}
const fresh = definitions(init);
const expected = new Map(fresh.map(row => [id(row), row]));
assert.ok(expected.size > 0);
assert.equal(expected.size, fresh.length, 'duplicate initial index');
for (const row of definitions(policy)) {
  assert.deepEqual(row, expected.get(id(row)), 'Import index differs: ' + id(row));
}
const migrated = inputs.indexes;
assert.ok(migrated.length);
for (const row of migrated) {
  assert.deepEqual(row, expected.get(id(row)), 'Upgrade index differs: ' + id(row));
}
const catalog = {indexes: fresh};
// Exercise the actual initializer's database selection, not only its static
// definitions: installed reset must build every index on demo_db and nowhere else.
function initialize(environment) {
  const selected = [], indexes = [];
  const collection = name => ({createIndex(key, options) {indexes.push(name + '/' + indexName(key, options));}, getIndexes:()=>[]});
  const database = new Proxy({getCollectionNames:()=>[], createCollection() {}, getUser:()=>({user:'existing'})},
    {get:(target,name)=>name in target ? target[name] : collection(name)});
  vm.runInNewContext(init, {
    process:{env:environment}, db:{getSiblingDB(name) {selected.push(name); return database;}}
  });
  return {selected,indexes};
}
const reset = initialize({MONGO_RESET_DATABASE:'demo_db', MONGO_REAL_DATABASE:'production_db',
  MONGO_APP_DATABASE:'production_db', MONGO_INITDB_DATABASE:'production_db', MONGO_E2E_DATABASE:'e2e_db'});
assert.deepEqual(reset.selected,['demo_db']);
assert.deepEqual(new Set(reset.indexes), new Set(expected.keys()));
for (const environment of [{MONGO_RESET_DATABASE:'production_db'}, {MONGO_RESET_DATABASE:''},
  {MONGO_RESET_DATABASE:'demo_db',MONGO_REAL_DATABASE:'demo_db'}]) {
  assert.throws(()=>initialize(environment),/Rejected Mongo initializer reset target/);
}
assert.deepEqual(initialize({MONGO_APP_DATABASE:'production_db',MONGO_E2E_DATABASE:'e2e_db'}).selected,
  ['demo_db','myscoutee_db','production_db','e2e_db']);
if (process.argv.includes('--print-catalog')) {
  console.log(JSON.stringify(catalog));
} else if (!process.argv.includes('--print-script')) {
  console.log(`PASS: all ${expected.size} fresh/runtime/upgrade index definitions agree.`);
} else {
  console.log(`
const catalog=${JSON.stringify(catalog)};
const prefix='qa_runtime_indexes_'+new ObjectId().toHexString();
const target=db.getSiblingDB(prefix);
function check(value,message){if(!value)throw Error(message);}
function initializeReset() {
 const process={env:{MONGO_RESET_DATABASE:'demo_db',MONGO_REAL_DATABASE:'production_db',
  MONGO_APP_USERNAME:prefix,MONGO_APP_PASSWORD:prefix}};
 const db={getSiblingDB(name){check(name==='demo_db','initializer selected a non-demo database');return target;}};
 ${init}
}
function migrate(db) {
 const files = {'/pinned/runtime-indexes.json':${JSON.stringify(JSON.stringify(inputs))},
  '/pinned/server-i18n.json':${JSON.stringify(JSON.stringify(messages))}};
 const require=()=>({readFileSync:path=>files[path]});
 const process={env:{MYSCOUTEE_MIGRATION_SEED_DIRECTORY:'/pinned'}};
 ${migration}
}
try {
 initializeReset();
 target.notificationRuleConfigs.insertOne({_id:'operator-rule',ruleKey:'retained',enabled:false,version:9});
 const before=EJSON.stringify(target.notificationRuleConfigs.find().toArray());
 for(const row of ${JSON.stringify(migrated)}) target.getCollection(row.collection).dropIndex(row.options.name);
 migrate(target);migrate(target);
 check(before===EJSON.stringify(target.notificationRuleConfigs.find().toArray()),'operator data changed');
 for(const row of ${JSON.stringify(migrated)}) {
  check(target.getCollection(row.collection).getIndexes().some(ix=>ix.name===row.options.name),'upgrade missed '+row.options.name);
 }
 // Reproduce the installed reset gap, then apply the actual canonical source.
 // Only this unique test database is reachable through initializeReset().
 target.countryPartitions.dropIndexes();
 initializeReset();initializeReset();
 check(before===EJSON.stringify(target.notificationRuleConfigs.find().toArray()),'initializer changed existing documents');
 for(const row of catalog.indexes){
  const actual=target.getCollection(row.collection).getIndexes().find(index=>index.name===row.options.name);
  check(actual&&JSON.stringify(actual.key)===JSON.stringify(row.key),'missing/key mismatch '+row.options.name);
  for(const field of ['unique','sparse','expireAfterSeconds','partialFilterExpression'])
   check(JSON.stringify(actual[field])===JSON.stringify(row.options[field]),'options mismatch '+row.options.name);
  // Mongo expands collation defaults; compare every explicitly declared option.
  for(const [field,value] of Object.entries(row.options.collation||{}))
   check(actual.collation?.[field]===value,'collation mismatch '+row.options.name+'/'+field);
 }
 target.notificationRuleConfigs.insertMany([{_id:'work',baseGroupId:'work',ruleKey:'retained'},
  {_id:'community',baseGroupId:'community',ruleKey:'retained'}]);
 let rejected=false;try{target.notificationRuleConfigs.insertOne({_id:'duplicate',baseGroupId:'work',ruleKey:'retained'});}
 catch(error){rejected=error.code===11000;}check(rejected,'same-group duplicates accepted');
 const plan=target.notificationRuleConfigs.find({baseGroupId:'work',ruleKey:'retained'}).explain('executionStats');
 check(plan.executionStats.totalDocsExamined===1,'scoped query does not examine exactly one document');
 check(JSON.stringify(plan.queryPlanner.winningPlan).includes('notification_rule_group_key'),'scoped lookup lost its index');
 print('PASS: '+catalog.indexes.length+' indexes, repeated upgrade and fresh initialization, retained operator data.');
} finally {if(target.getUser(prefix))target.dropUser(prefix);target.dropDatabase();}
`);
}
