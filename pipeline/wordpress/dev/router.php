<?php
/**
 * Router for PHP's built-in server (local development only):
 *   php -S 127.0.0.1:8881 -t <site> pipeline/wordpress/dev/router.php
 *
 * Real files and directories are served by php -S itself; every other path goes
 * through WordPress, so pretty permalinks and /wp-json/ work without Apache or nginx.
 */

PHP_SAPI === 'cli-server' || exit(1); // only ever a php -S router

$lotus_root = rtrim($_SERVER['DOCUMENT_ROOT'], '/');
$lotus_path = rawurldecode((string) parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH));

// Never serve dotfiles: the theme symlink points at the repo root, which holds .git.
if (str_contains($lotus_path, '/.')) {
    http_response_code(404);
    return true;
}

if (file_exists($lotus_root . $lotus_path)) {
    return false;
}

chdir($lotus_root);
require $lotus_root . '/index.php';
