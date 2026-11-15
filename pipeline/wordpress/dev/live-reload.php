<?php
/**
 * Plugin Name: Lotus dev: live reload
 * Description: Local development only, installed by dev-env.sh (skip it with LOTUS_LIVE_RELOAD=0). Open pages reload themselves when the live site changes (a publish or an undo), so a demo shows the price change and the revert without anyone pressing refresh. Real sites never get this: visitors see a change on their next page load, and the pipeline purges page caches on publish.
 */

defined('ABSPATH') || exit;

/**
 * Fingerprint of what visitors see: the managed settings plus the newest published content.
 * Read straight from the database so object caches and preview filters cannot mask a change.
 */
function lotus_dev_live_version(): string
{
    global $wpdb;
    $settings = (string) $wpdb->get_var(
        $wpdb->prepare("SELECT option_value FROM {$wpdb->options} WHERE option_name = %s", 'lotus_settings_live')
    );
    $content = (string) $wpdb->get_var(
        "SELECT MAX(post_modified_gmt) FROM {$wpdb->posts} WHERE post_status = 'publish' AND post_type IN ('post', 'page')"
    );
    return substr(hash('sha256', $settings . '|' . $content), 0, 16);
}

add_action('rest_api_init', static function (): void {
    register_rest_route('lotus-dev/v1', '/version', [
        'methods' => 'GET',
        'permission_callback' => '__return_true', // dev only, and it reveals nothing but a hash
        'callback' => static function (): WP_REST_Response {
            $response = new WP_REST_Response(['version' => lotus_dev_live_version()]);
            $response->header('Cache-Control', 'no-store');
            return $response;
        },
    ]);
});

// Front-end pages only. The same script runs on preview pages too, so live and preview stay
// identical apart from the staged change (the QA checks compare their text, scripts excluded).
add_action('wp_footer', static function (): void {
    if (is_admin()) {
        return;
    }
    $config = wp_json_encode([
        'url' => rest_url('lotus-dev/v1/version'),
        'version' => lotus_dev_live_version(),
    ]);
    ?>
<script id="lotus-dev-live-reload">
(function (config) {
  var seen = config.version, KEY = "lotus-dev-updated";
  function check() {
    fetch(config.url, { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (data && data.version && data.version !== seen) {
          try { sessionStorage.setItem(KEY, "1"); } catch (e) {}
          location.reload();
        }
      })
      .catch(function () {});
  }
  setInterval(function () { if (!document.hidden) check(); }, 1500);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) check(); });
  try {
    if (sessionStorage.getItem(KEY)) {
      sessionStorage.removeItem(KEY);
      var note = document.createElement("div");
      note.textContent = "Site updated";
      note.setAttribute("role", "status");
      note.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:9999;padding:10px 16px;border-radius:999px;" +
        "background:#1f1a24;color:#fff;font:600 14px/1.2 system-ui,sans-serif;box-shadow:0 6px 20px rgba(0,0,0,.25)";
      document.body.appendChild(note);
      setTimeout(function () { note.remove(); }, 3000);
    }
  } catch (e) {}
})(<?php echo $config; ?>);
</script>
    <?php
});
