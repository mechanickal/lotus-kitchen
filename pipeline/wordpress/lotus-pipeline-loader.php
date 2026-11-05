<?php
/**
 * Plugin Name: Lotus Pipeline (loader)
 * Description: WordPress only auto-loads PHP files directly inside mu-plugins/, so this loads lotus-pipeline/.
 */

defined('ABSPATH') || exit;

require __DIR__ . '/lotus-pipeline/lotus-pipeline.php';
