<!DOCTYPE html>
<html <?php language_attributes(); ?>>
<head>
<meta charset="<?php bloginfo('charset'); ?>">
<meta name="viewport" content="width=device-width, initial-scale=1">
<?php wp_head(); ?>
</head>
<body <?php body_class(); ?>>
<?php wp_body_open(); ?>
<header class="site-header"><div class="wrap">
  <a class="brand" href="<?php echo esc_url(home_url('/')); ?>"><svg class="brand-mark" viewBox="0 0 32 32" width="28" height="28" aria-hidden="true" focusable="false"><path d="M16.2 4.6c3.4 3.6 4.4 8.3-.3 15.6-4.4-7.6-3.1-11.9.3-15.6Z" fill="currentColor"/><path d="M14.6 21.2C9.7 19.8 6.1 15.9 5.2 10.4c4.6.8 8.2 3.6 9.4 10.8ZM17.5 21.1c5-1.2 8.6-5.1 9.6-10.3-4.7.5-8.4 3.2-9.6 10.3Z" fill="currentColor" opacity=".7"/><path d="M4.6 24.8c3.9 1.4 7.6 2.1 11.5 2 3.6-.1 7.2-.8 11.3-2.4" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg> <?php bloginfo('name'); ?></a>
  <nav class="nav" aria-label="<?php esc_attr_e('Primary', 'lotus-kitchen'); ?>"><?php wp_nav_menu(['theme_location' => 'primary', 'container' => false, 'fallback_cb' => 'wp_page_menu']); ?></nav>
</div></header>
