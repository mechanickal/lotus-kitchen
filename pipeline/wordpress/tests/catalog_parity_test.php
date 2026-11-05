<?php
/**
 * Fails when the PHP settings rules (lotus-pipeline/includes/Catalog.php) drift from
 * docs/ai-agency/rag/lotus-kitchen/settings-catalog.json, the copy the orchestrator uses.
 *
 *   php catalog_parity_test.php [path/to/settings-catalog.json]
 */

use Lotus\Pipeline\Catalog;

PHP_SAPI === 'cli' || exit(1); // a theme deployed from a clone would otherwise serve this over HTTP

define('ABSPATH', __DIR__ . '/'); // plugin files refuse to load without it; Catalog needs nothing else
require dirname(__DIR__) . '/lotus-pipeline/includes/Catalog.php';

$path = $argv[1] ?? dirname(__DIR__, 3) . '/docs/ai-agency/rag/lotus-kitchen/settings-catalog.json';
$catalog = json_decode((string) file_get_contents($path), true, 512, JSON_THROW_ON_ERROR);
$failures = [];

/** cta_url lists its hosts in prose: "https:// on allow-listed hosts: a, b, c". */
function allowed_hosts(array $setting): array
{
    if (isset($setting['allowed_hosts'])) {
        return $setting['allowed_hosts'];
    }
    foreach ($setting['allowed'] ?? [] as $rule) {
        if (preg_match('/hosts:\s*(.+)$/', $rule, $m)) {
            return array_map('trim', explode(',', $m[1]));
        }
    }
    return [];
}

if ($catalog['schema_version'] !== Catalog::SCHEMA_VERSION) {
    $failures[] = "schema_version: JSON {$catalog['schema_version']}, PHP " . Catalog::SCHEMA_VERSION;
}

$live = [];
foreach ($catalog['settings'] as $setting) {
    if ($setting['status'] === 'live') {
        $live[$setting['key']] = $setting;
    }
}
$rules = Catalog::rules();

foreach (array_keys(array_diff_key($live, $rules)) as $key) {
    $failures[] = "$key: live in the JSON catalog but missing from Catalog.php";
}
foreach (array_keys(array_diff_key($rules, $live)) as $key) {
    $failures[] = "$key: in Catalog.php but not live in the JSON catalog";
}

foreach (array_intersect_key($live, $rules) as $key => $json) {
    $expected = array_filter([
        'type' => $json['type'],
        'format' => $json['format'] ?? null,
        'min' => $json['min'] ?? null,
        'max' => $json['max'] ?? null,
        'max_length' => $json['max_length'] ?? null,
        'allow_empty' => $json['allow_empty'] ?? null,
        'allowed_hosts' => $json['type'] === 'url' ? allowed_hosts($json) : null,
    ], static fn($value) => $value !== null);
    $expected['default'] = $json['default'] ?? null;

    $actual = $rules[$key];
    ksort($expected);
    ksort($actual);
    if ($expected !== $actual) {
        $failures[] = "$key: JSON " . json_encode($expected, JSON_UNESCAPED_UNICODE) . "\n" . str_repeat(' ', strlen($key) + 2) . 'PHP  ' . json_encode($actual, JSON_UNESCAPED_UNICODE);
    }
}

if ($failures !== []) {
    fwrite(STDERR, "Catalog drift between Catalog.php and $path:\n- " . implode("\n- ", $failures) . "\n");
    exit(1);
}
printf("catalog parity: %d live settings match %s\n", count($rules), basename($path));
