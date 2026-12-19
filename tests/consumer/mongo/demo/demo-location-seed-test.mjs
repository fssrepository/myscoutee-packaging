import { pathToFileURL as _contractFileURL } from 'node:url';
import { resolve as _contractResolve } from 'node:path';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const root = _contractFileURL(_contractResolve(process.env.MYSCOUTEE_PACKAGING_PROJECT_ROOT ?? process.cwd()) + '/');
const read = name => JSON.parse(fs.readFileSync(new URL(name, root), 'utf8'));
function contains(ring, x, y) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [a, b] = ring[i], [c, d] = ring[j];
    if ((b > y) !== (d > y) && x < (c - a) * (y - b) / (d - b) + a) inside = !inside;
  }
  return inside;
}
for (const database of ['demo_db', 'e2e_db']) {
  const users = read(`server/docker/conf/mongodb/${database}/users.json`);
  const partitions = read(`server/docker/conf/mongodb/${database}/countryPartitions.json`);
  assert.ok(users.length > 0);
  for (const user of users) {
    const point = user.locationCoordinates;
    assert.ok(Number.isFinite(point?.latitude) && Number.isFinite(point?.longitude), user.userId);
    const partition = partitions.find(row => row.partitionKey === user.partitionKey);
    assert.ok(partition, user.userId);
    const polygons = partition.geometry.type === 'MultiPolygon'
      ? partition.geometry.coordinates : [partition.geometry.coordinates];
    assert.ok(polygons.some(rings => contains(rings[0], point.longitude, point.latitude)
      && !rings.slice(1).some(hole => contains(hole, point.longitude, point.latitude))), user.userId);
  }
}
console.log('PASS: sample profile locations match their country partitions.');
