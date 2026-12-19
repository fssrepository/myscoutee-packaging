{
// A schema version is the release that last changed the database.
const fs = require('fs');
const crypto = require('crypto');
const directory = process.env.MYSCOUTEE_MIGRATION_DIRECTORY;
if (!directory) throw new Error('Missing migration directory.');
const baseline = '1.5.2';
const key = {_id: 'deployment-configuration'};
const configuration = db.deploymentConfigurations.findOne(key, {schemaVersion: 1});
if (!configuration) throw new Error('Missing deployment configuration.');
const compare = (left, right) => {
    const a = left.split('.').map(Number);
    const b = right.split('.').map(Number);
    return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
};
// Older partial releases installed NNN-description.js scripts alongside the package.
// They are covered by the baseline and their original receipts remain untouched.
const versions = fs.readdirSync(directory, {withFileTypes: true})
    .filter(entry => entry.isDirectory() && /^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)$/.test(entry.name))
    .map(entry => entry.name).sort(compare);
if (!versions.length || compare(versions[0], baseline) <= 0) throw new Error('Invalid release migrations.');
let current = configuration.schemaVersion;
if (current === 5) {
    // The last numeric release used schema 5 on both products.
    const result = db.deploymentConfigurations.updateOne({...key, schemaVersion: 5},
        {$set: {schemaVersion: baseline}, $inc: {version: 1}});
    if (!result.matchedCount) throw new Error('Configuration changed during baseline registration.');
    current = baseline;
}
if (current !== baseline && !versions.includes(current)) throw new Error('Unsupported source schema.');
for (const id of versions) {
    const release = directory + '/' + id;
    const path = release + '/migrate.js';
    const checksum = crypto.createHash('sha256').update(fs.readFileSync(path)).digest('hex');
    const seedDirectory = release + '/seeds';
    let seedSha256;
    if (fs.existsSync(seedDirectory)) {
        const hash = crypto.createHash('sha256');
        const seeds = fs.readdirSync(seedDirectory).filter(name => name.endsWith('.json')).sort();
        if (!seeds.length) throw new Error('Empty migration seed directory: ' + id);
        for (const name of seeds) hash.update(name + '\0').update(fs.readFileSync(seedDirectory + '/' + name)).update('\0');
        seedSha256 = hash.digest('hex');
    }
    const applied = db.schemaMigrations.findOne({_id: id});
    if (applied) {
        if (applied.sha256 !== checksum || applied.seedSha256 !== seedSha256) {
            throw new Error('Applied migration or inputs changed: ' + id);
        }
        print('Already applied: ' + id);
    } else {
        // Fresh imports contain every change through their declared schema.
        if (compare(id, current) <= 0) continue;
        const original = process.env.MYSCOUTEE_MIGRATION_SEED_DIRECTORY;
        try {
            if (seedSha256) process.env.MYSCOUTEE_MIGRATION_SEED_DIRECTORY = seedDirectory;
            load(path);
        } finally {
            if (original === undefined) delete process.env.MYSCOUTEE_MIGRATION_SEED_DIRECTORY;
            else process.env.MYSCOUTEE_MIGRATION_SEED_DIRECTORY = original;
        }
        db.schemaMigrations.insertOne({_id: id, sha256: checksum, appliedAt: new Date(),
            ...(seedSha256 ? {seedSha256} : {})});
        print('Recorded migration: ' + id);
    }
    // A restart after a successful receipt but before the version update resumes here.
    if (compare(id, current) > 0) {
        const result = db.deploymentConfigurations.updateOne({...key, schemaVersion: current},
            {$set: {schemaVersion: id}, $inc: {version: 1}});
        if (!result.matchedCount) throw new Error('Configuration changed during migration: ' + id);
        current = id;
    }
}
}
