from __future__ import annotations
import copy
import unittest
from scripts.dependency_policy import REQUIRED_CHECKS, TRUSTED_AUTHOR, eligible, permitted_change
from scripts.update_versions import UpdateError, extract_pins, replace_pins

# Policy examples must not move when the dependency updater edits Dockerfile.
# Otherwise a fixed target version eventually becomes a checksum-only change.
BASE = f"""ARG ALPINE_IMAGE=alpine:3.23@sha256:{'a' * 64}
ARG APK_REFRESH_SHA256={'e' * 64}
FROM ${{ALPINE_IMAGE}}
ENV NGINX_VERSION=1.30.5
ENV PCRE_VERSION=10.49
ENV ZLIB_VERSION=1.3.2
ENV NGINX_SHA256={'b' * 64}
ENV PCRE_SHA256={'c' * 64}
ENV ZLIB_SHA256={'d' * 64}
ENV BROTLI_COMMIT={'a' * 40}
ENV HEADERS_MORE_COMMIT={'b' * 40}
ENV COOKIE_FLAG_COMMIT={'c' * 40}
STOPSIGNAL SIGQUIT
"""
PINS = extract_pins(BASE)
NEW_PINS = PINS | {'NGINX_VERSION': '1.30.6', 'NGINX_SHA256': 'f' * 64}
HEAD = replace_pins(BASE, NEW_PINS)
SHA = 'a' * 40


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.pr = {'state': 'OPEN', 'isDraft': False, 'author': {'login': TRUSTED_AUTHOR, 'is_bot': True},
                   'baseRefName': 'master', 'headRefName': 'ci/update-pinned-versions',
                   'isCrossRepository': False, 'mergeStateStatus': 'CLEAN', 'headRefOid': SHA,
                   'labels': [{'name': 'dependencies'}, {'name': 'automated pr'}]}
        self.checks = [{'id': i, 'name': name, 'status': 'completed', 'conclusion': 'success',
                        'head_sha': SHA, 'app': {'slug': 'github-actions'}} for i, name in enumerate(sorted(REQUIRED_CHECKS), 1)]

    def evaluate(self, pr=None, checks=None, head=HEAD, files=None):
        return eligible(pr or self.pr, files if files is not None else ['Dockerfile'],
                        self.checks if checks is None else checks, BASE, head)

    def test_trusted_patch_after_all_checks(self):
        self.assertTrue(self.evaluate())

    def test_patch_policy_across_release_versions(self):
        for current, updated in [('1.30.5', '1.30.6'), ('1.30.6', '1.30.7'),
                                 ('1.32.0', '1.32.1')]:
            with self.subTest(current=current, updated=updated):
                base = replace_pins(BASE, PINS | {'NGINX_VERSION': current})
                head = replace_pins(BASE, NEW_PINS | {'NGINX_VERSION': updated})
                self.assertTrue(eligible(self.pr, ['Dockerfile'], self.checks, base, head))
                checksum_only = replace_pins(base, PINS | {
                    'NGINX_VERSION': current, 'NGINX_SHA256': 'f' * 64})
                self.assertFalse(permitted_change(base, checksum_only))

    def test_untrusted_metadata_and_files(self):
        for key, value in [('author', {'login': 'github-actions[bot]', 'is_bot': True}), ('author', {'login': TRUSTED_AUTHOR, 'is_bot': False}), ('state', 'CLOSED'),
                           ('isDraft', True), ('isCrossRepository', True), ('baseRefName', 'other'),
                           ('headRefName', 'attacker'), ('mergeStateStatus', 'BLOCKED'), ('labels', [])]:
            with self.subTest(key=key):
                self.assertFalse(self.evaluate(pr=self.pr | {key: value}))
        self.assertFalse(self.evaluate(files=['Dockerfile', 'scripts/dependency_policy.py']))

    def test_missing_skipped_cancelled_old_head_and_spoofed_checks(self):
        self.assertFalse(self.evaluate(checks=[]))
        for value in ['failure', 'cancelled', 'skipped', 'neutral', None]:
            checks = copy.deepcopy(self.checks)
            checks[0]['conclusion'] = value
            self.assertFalse(self.evaluate(checks=checks))
        for field, value in [('head_sha', 'b' * 40), ('status', 'in_progress'), ('app', {'slug': 'other'})]:
            checks = copy.deepcopy(self.checks)
            checks[0][field] = value
            self.assertFalse(self.evaluate(checks=checks))
        checks = self.checks + [self.checks[0] | {'id': 100, 'conclusion': 'failure'}]
        self.assertFalse(self.evaluate(checks=checks))

    def test_branch_moves_downgrades_code_changes_and_stale_checksum_blocked(self):
        for pins in [NEW_PINS | {'NGINX_VERSION': '1.32.0'}, NEW_PINS | {'ZLIB_VERSION': '1.2.0'},
                     NEW_PINS | {'NGINX_SHA256': PINS['NGINX_SHA256']},
                     PINS | {'NGINX_SHA256': 'e' * 64},
                     NEW_PINS | {'ALPINE_IMAGE': PINS['ALPINE_IMAGE'].replace('3.23', '3.24')}]:
            self.assertFalse(permitted_change(BASE, replace_pins(BASE, pins)))
        self.assertFalse(permitted_change(BASE, HEAD.replace('SIGQUIT', 'SIGTERM')))
        self.assertFalse(permitted_change(BASE, BASE))

    def test_invalid_and_duplicate_pins_rejected(self):
        with self.assertRaises(UpdateError):
            replace_pins(BASE, NEW_PINS | {'BROTLI_COMMIT': 'main'})
        with self.assertRaises(UpdateError):
            extract_pins(BASE + '\nENV NGINX_VERSION=1.30.5\n')

    def test_version_and_checksum_replaced_together(self):
        self.assertEqual(extract_pins(HEAD), NEW_PINS)
        self.assertIn('FROM ${ALPINE_IMAGE}', HEAD)


if __name__ == '__main__':
    unittest.main()


class MergeCredentialTests(unittest.TestCase):
    def test_checked_head_and_app_credential_are_required(self):
        import os
        from unittest.mock import patch
        from scripts.dependency_policy import merge_checked_pr
        with patch.dict(os.environ, {'GH_TOKEN': 'read-fixture', 'DEPENDENCY_MERGE_TOKEN': 'app-fixture'}), \
             patch('scripts.dependency_policy.subprocess.run') as merge:
            merge_checked_pr('owner/repo', '1', SHA)
        command = merge.call_args.args[0]
        self.assertIn('--match-head-commit', command)
        self.assertEqual(command[-1], SHA)
        self.assertNotIn('--admin', command)
        self.assertEqual(merge.call_args.kwargs['env']['GH_TOKEN'], 'app-fixture')
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(KeyError):
            merge_checked_pr('owner/repo', '1', SHA)
