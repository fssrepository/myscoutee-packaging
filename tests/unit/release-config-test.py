#!/usr/bin/env python3
"""Exercise configured release inputs without building or running applications."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('social_filters', ROOT / 'release/audit/render-social-filters.py')
filters = importlib.util.module_from_spec(spec)
spec.loader.exec_module(filters)
DEFAULTS = json.loads((ROOT / 'release/lib/defaults.json').read_text())


class ReleaseConfiguration(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / 'config/packaging/release'
        self.config.mkdir(parents=True)

    def test_overrides_keep_shared_defaults_and_existing_debian_image_owner(self):
        (self.config / 'settings.json').write_text(json.dumps({
            'schemaVersion': 1, 'build': {'frontendScript': 'build:custom'}}))
        debian = self.root / 'config/packaging/debian'
        debian.mkdir()
        (debian / 'lifecycle.json').write_text(json.dumps({'schemaVersion': 1,
            'requiredImages': [{'environment': 'MONGO_IMAGE', 'default': 'registry.invalid/mongo:fixture', 'label': 'MongoDB'}]}))
        output = subprocess.check_output(['bash', '-c',
            'source "$1"; release_config_load "$2"; release_config_value .build.frontendScript; '
            'release_config_value .build.nginxNativeImage; release_official_image MONGO_IMAGE',
            '_', str(ROOT / 'release/lib/release-config.sh'), str(self.root)], text=True)
        self.assertEqual(output.splitlines(), ['build:custom', DEFAULTS['build']['nginxNativeImage'], 'registry.invalid/mongo:fixture'])

    def test_release_frontend_follows_the_product_submodule_path(self):
        for path in (None, 'frontend', 'myscoutee-frontend'):
            if path:
                (self.root / '.gitmodules').write_text(f'[submodule "frontend"]\npath = {path}\n')
            actual = subprocess.check_output(['bash', '-c', 'unset MYSCOUTEE_FRONTEND_DIR; source "$1"; release_frontend_directory "$2"',
                '_', ROOT / 'release/lib/release-config.sh', self.root], text=True)
            self.assertEqual(actual.strip(), str(self.root / (path or 'frontend') / 'angular'))

    def test_explicit_frontend_directory_overrides_checkout(self):
        actual = subprocess.check_output(['bash', '-c',
            'source "$1"; MYSCOUTEE_FRONTEND_DIR="$2/custom web" release_frontend_directory "$2"',
            '_', ROOT / 'release/lib/release-config.sh', self.root], text=True)
        self.assertEqual(actual.strip(), str(self.root / 'custom web'))

    def test_image_compatibility_uses_product_versions_and_respects_explicit_empty(self):
        def read(*args):
            return subprocess.run(['bash', '-ec',
                'unset MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS; source "$1"; '
                'if (( $# == 3 )); then MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS="$3"; fi; '
                'release_image_compatibility "$2"; printenv MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS',
                '_', ROOT / 'release/lib/release-config.sh', self.root, *args], text=True, capture_output=True)
        self.assertEqual(read().stdout, '\n')
        policy = self.root / 'config/ci/project.json'
        policy.parent.mkdir()
        policy.write_text(json.dumps({'variables': {'MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS': '1.5.0'}}))
        self.assertEqual(read().stdout, '1.5.0\n')
        self.assertEqual(read('').stdout, '\n')
        self.assertEqual(read('1.5.1,1.5.2-qa.1').stdout, '1.5.1,1.5.2-qa.1\n')
        self.assertNotEqual(read('1.5.*').returncode, 0)

    def test_debian_version_selects_only_the_server_image_variant(self):
        for name, product in json.loads((ROOT / 'tests/fixtures/debian-products.json').read_text()).items():
            with self.subTest(product=name):
                policy = self.config.parent / 'release-project.json'
                policy.write_text(json.dumps({'schemaVersion': 1, **product['release']}))
                policy.chmod(0o644)
                subprocess.run(['bash', '-euc', """
                    source "$1"
                    release_project_load "$2" "$(id -u)"
                    release_project_parse_deb 1.5.2
                    [[ -z "$(release_project_suffix 1.5.2)" ]]
                    for invalid in 1.5.2-go 1.6.0 1.6.0-other; do
                        if release_project_parse_deb "$invalid"; then exit 1; fi
                    done
                    for lang in java go rust python nodejs dotnet php; do
                        release_project_parse_deb "1.6.0~qa.1-$lang"
                        [[ "$RELEASE_PRODUCT_VERSION" == 1.6.0-qa.1 ]]
                        release_project_parse_deb "1.6.0-$lang"
                        [[ "$RELEASE_PRODUCT_VERSION" == 1.6.0 ]]
                        release_project_images "$RELEASE_PRODUCT_VERSION" | jq -e --arg lang "$lang" '
                            any(.service == "server") and all(.[];
                            .reference == (.repository + ":1.6.0" +
                                (if .service == "server" then "-" + $lang else "" end) + "-" + .tagSuffix))
                        ' >/dev/null
                    done
                """, '_', ROOT / 'release/lib/release-project.sh', self.config.parent], check=True)

    def test_build_uses_one_server_with_compose_precedence(self):
        def selected(override=None):
            return subprocess.check_output(['bash', '-euc', """
                unset SERVER_LANGUAGE
                source "$1"
                if [[ $# == 3 ]]; then export SERVER_LANGUAGE="$3"; fi
                release_backend_language "$2"
            """, '_', ROOT / 'release/lib/release-config.sh', self.root,
                *([] if override is None else [override])], text=True).strip()

        self.assertEqual(selected(), 'go')
        (self.root / '.env').write_text('SERVER_LANGUAGE=java\n')
        self.assertEqual(selected(), 'java')
        self.assertEqual(selected('rust'), 'rust')
        self.assertEqual(selected(''), 'go')
        (self.root / '.env').write_text('SERVER_LANGUAGE=\n')
        self.assertEqual(selected(), 'go')

    def test_default_build_dispatches_only_the_go_artifact(self):
        output = subprocess.check_output(['bash', '-euc', """
            unset SERVER_LANGUAGE
            source "$1"
            docker() { printf '%s\\n' "$*"; }
            release_build_backend "$2"
        """, '_', ROOT / 'release/lib/release-config.sh', self.root], text=True)
        self.assertEqual(len(output.splitlines()), 1)
        self.assertIn('--build-arg SERVER_LANGUAGE=go ', output)
        self.assertIn('--build-context server-base=../../myscoutee-base/server/go ', output)
        self.assertIn('type=local,dest=app/go/build/libs', output)

    def test_additional_languages_need_a_matching_project_and_recipe(self):
        for lang in ('python', 'nodejs', 'dotnet', 'php'):
            def select():
                return subprocess.run(['bash', '-ec',
                    'source "$1"; SERVER_LANGUAGE="$2" release_backend_language "$3"',
                    '_', ROOT / 'release/lib/release-config.sh', lang, self.root],
                    capture_output=True, text=True)
            self.assertNotEqual(select().returncode, 0)
            recipe = self.root / 'docker/images/server' / lang / 'e2e/Dockerfile'
            recipe.parent.mkdir(parents=True)
            recipe.touch()
            (self.root / 'app' / lang).mkdir(parents=True)
            self.assertEqual(select().stdout.strip(), lang)

    def test_malformed_settings_fail(self):
        (self.config / 'settings.json').write_text('{"schemaVersion": 2}')
        result = subprocess.run(['bash', '-c', 'source "$1"; release_config_load "$2"',
            '_', str(ROOT / 'release/lib/release-config.sh'), str(self.root)], capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_default_social_exceptions_retain_text_and_exact_seed_matching(self):
        text, seeds = filters.render(DEFAULTS['audit'])
        for name, source in [('text', text), ('seeds', seeds)]:
            (self.root / name).write_text(source)
        url = 'https://www.instagram.com/myscoutee'
        self.assertEqual(subprocess.check_output(['sed', '-f', str(self.root / 'text')], input=url.upper().encode()), b'')
        self.assertEqual(subprocess.check_output(['sed', '-f', str(self.root / 'seeds')], input=json.dumps(url).encode()), b'""')
        longer = json.dumps(url + '/custom')
        self.assertEqual(subprocess.check_output(['sed', '-f', str(self.root / 'seeds')], input=longer.encode()).decode(), longer)

    def test_custom_urls_are_literals_in_sed(self):
        url = 'https://instagram.com/profile.name?x=1+2[3]#anchor'
        text, _ = filters.render({'allowedSocialUrls': [url], 'allowedSeedSocialUrls': []})
        path = self.root / 'filter'
        path.write_text(text)
        self.assertEqual(subprocess.check_output(['sed', '-f', str(path)], input=url.encode()), b'')
        other = url.replace('profile.name', 'profileXname')
        self.assertEqual(subprocess.check_output(['sed', '-f', str(path)], input=other.encode()).decode(), other)
        with self.assertRaises(ValueError):
            filters.render({'allowedSocialUrls': ['https://example.invalid/\ninvalid'], 'allowedSeedSocialUrls': []})

    def archive_audit(self, name, body, policy=None):
        archive = self.root / 'application.jar'
        with zipfile.ZipFile(archive, 'w') as output:
            output.writestr(name, body)
        args = ['python3', str(ROOT / 'release/audit/audit-nested-archive.py'), str(archive)]
        if policy is not None:
            selected = self.root / 'settings.json'
            selected.write_text(json.dumps(policy))
            args.append(str(selected))
        return subprocess.run(args, capture_output=True).returncode

    def test_nested_archives_use_selected_exceptions_without_allowing_credentials(self):
        name = 'BOOT-INF/classes/application.json'
        custom_url = 'https://instagram.com/custom-product'
        self.assertEqual(self.archive_audit(name, custom_url), 1)
        policy = json.loads(json.dumps(DEFAULTS))
        policy['audit']['allowedSocialUrls'] = [custom_url]
        self.assertEqual(self.archive_audit(name, custom_url, policy), 0)
        self.assertEqual(self.archive_audit(name, 'https://instagram.com/another-product', policy), 1)
        self.assertEqual(self.archive_audit('BOOT-INF/classes/firebase-service-account.json', '{}', policy), 1)
        self.assertEqual(self.archive_audit('com/google/api/client/googleapis/google.p12', b'unreviewed credential', policy), 1)
        self.assertEqual(self.archive_audit(name, 'someone@gmail.com', policy), 1)


if __name__ == '__main__':
    unittest.main()
