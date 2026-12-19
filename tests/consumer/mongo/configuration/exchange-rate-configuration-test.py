#!/usr/bin/env python3
"""Check payment defaults in the normal Mongo import."""
import json
import os
from pathlib import Path

root = Path(os.environ.get('MYSCOUTEE_PACKAGING_PROJECT_ROOT', Path.cwd()))
CONTRACT = json.loads((Path(os.environ.get('MYSCOUTEE_PACKAGING_PROJECT_ROOT', Path.cwd())) / 'config/packaging/tests/contract-inputs.json').read_text())['contracts']['exchange-rate-configuration-test']
CONTRACT_INPUTS = CONTRACT['inputs']
CONTRACT_EXPECTATIONS = CONTRACT.get('expectations', {})
seeds = {name: json.loads((root / CONTRACT_INPUTS['mongodb__name__deploymentConfigurations_json'].format(name=name)).read_text())[0]
         for name in ('demo_db', 'e2e_db', 'myscoutee_db')}
demo_url = CONTRACT_EXPECTATIONS['demoExchangeRateUrl']
real_url = CONTRACT_EXPECTATIONS['productionExchangeRateUrl']
assert seeds['demo_db']['payment']['exchangeRateUrl'] == seeds['e2e_db']['payment']['exchangeRateUrl'] == demo_url
assert seeds['myscoutee_db']['payment']['exchangeRateUrl'] == real_url
for name in ('server/docker-compose-dev.yml', 'server/docker-compose-prod.yml', 'config/packaging/compose/docker-compose.production.yml'):
    content = (root / name).read_text()
    assert 'PAYMENT_SIMULATOR_BASE_URL: "http://payment-simulator:18082"' in content, name
    assert '  exchange-rate-simulator:' not in content, name
print('PASS: production and demo exchange-rate defaults and simulator selection.')
