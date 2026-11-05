<?php get_header(); ?>
<?php
// Theme photos: assets/img/<name>-<width>.jpg (see assets/img/CREDITS.md). Returns an
// escaped <img> with srcset, or '' when no file exists, so a theme installed without
// its assets still renders cleanly. Width/height come from the file: no layout shift.
$lotus_img = static function (string $name, array $widths, int $src_width, string $sizes, string $alt, string $class, array $extra = []): string {
    $srcset = [];
    $src = null;
    foreach ($widths as $w) {
        $rel = 'assets/img/' . $name . '-' . (int) $w . '.jpg';
        if (!is_file(get_theme_file_path($rel))) { continue; }
        $srcset[] = esc_url(get_theme_file_uri($rel)) . ' ' . (int) $w . 'w';
        if ($src === null || $w <= $src_width) { $src = $rel; }
    }
    $size = $src === null ? false : @getimagesize(get_theme_file_path($src));
    if (!$size) { return ''; }
    $html = '<img class="' . esc_attr($class) . '" src="' . esc_url(get_theme_file_uri($src)) . '" srcset="' . esc_attr(implode(', ', $srcset))
        . '" sizes="' . esc_attr($sizes) . '" width="' . (int) $size[0] . '" height="' . (int) $size[1] . '" alt="' . esc_attr($alt) . '" decoding="async"';
    foreach ($extra as $attr => $value) { $html .= ' ' . esc_attr($attr) . '="' . esc_attr($value) . '"'; }
    return $html . '>';
};
$lotus_card_img = static function (string $name, string $alt) use ($lotus_img): string {
    $img = $lotus_img($name, [480, 960], 960, '(min-width: 1080px) 336px, (min-width: 800px) 31vw, (min-width: 560px) 48vw, 100vw', $alt, 'card-img', ['loading' => 'lazy']);
    return $img === '' ? '' : '<span class="card-media">' . $img . '</span>';
};
$lotus_hero = $lotus_img('hero', [900, 1600, 2400], 1600, '(max-width: 639px) 200vw, (max-width: 899px) 115vw, 100vw', __('Illustration of a bowl of laksa with prawns, tofu puffs, half an egg and rice noodles in orange curry broth, with chopsticks, red chillies and lime halves', 'lotus-kitchen'), 'hero-img', ['fetchpriority' => 'high']);
?>
<section class="hero<?php echo $lotus_hero === '' ? '' : ' has-photo'; ?>"><?php echo $lotus_hero; // Escaped in $lotus_img. ?><div class="wrap">
  <p class="eyebrow"><?php bloginfo('name'); ?></p>
  <h1><?php echo esc_html(lotus('hero_title')); ?></h1>
  <p class="lede"><?php echo esc_html(lotus('hero_sub')); ?></p>
  <a class="btn" href="<?php echo esc_url(lotus_cta_url()); ?>"><?php echo esc_html(lotus('cta_label')); ?></a>
</div></section>

<div class="wrap promos">
  <div class="card ticket"><span class="stamp" aria-hidden="true">Weekday deal</span><h3><?php esc_html_e('Weekday Lunch Promo', 'lotus-kitchen'); ?></h3><div class="price"><?php echo esc_html(lotus_price('promo_lunch')); ?></div><p><?php echo esc_html(lotus('promo_lunch_note')); ?></p></div>
  <div class="card ticket"><span class="stamp stamp-alt" aria-hidden="true">Sat &amp; Sun</span><h3><?php esc_html_e('Weekend Brunch Promo', 'lotus-kitchen'); ?></h3><div class="price"><?php echo esc_html(lotus_price('promo_brunch')); ?></div><p><?php echo esc_html(lotus('promo_brunch_note')); ?></p></div>
</div>

<div class="wrap section-head"><p class="kicker" aria-hidden="true">On the menu</p></div>
<div class="wrap cards">
  <a class="card" href="<?php echo esc_url(home_url('/lunch-menu/')); ?>"><?php echo $lotus_card_img('lunch', __('Illustration of Hainanese chicken rice: sliced chicken with spring onion, a dome of rice and cucumber on a white plate, with chilli, ginger and dark soy dips', 'lotus-kitchen')); // Escaped. ?><span class="dish" aria-hidden="true">Hainanese chicken rice</span><h3><?php esc_html_e('Lunch Menu', 'lotus-kitchen'); ?></h3><p><?php esc_html_e('Hawker favourites, refined.', 'lotus-kitchen'); ?></p></a>
  <a class="card" href="<?php echo esc_url(home_url('/weekend-brunch/')); ?>"><?php echo $lotus_card_img('brunch', __('Illustration of kaya butter toast, a bowl of soft-boiled eggs with soy sauce and two cups of kopi on a marble table', 'lotus-kitchen')); // Escaped. ?><span class="dish" aria-hidden="true">Kaya toast, eggs &amp; kopi</span><h3><?php esc_html_e('Weekend Brunch', 'lotus-kitchen'); ?></h3><p><?php esc_html_e('Slow mornings, big tables.', 'lotus-kitchen'); ?></p></a>
  <a class="card" href="<?php echo esc_url(home_url('/desserts/')); ?>"><?php echo $lotus_card_img('desserts', __('Illustration of pink, green and white mochi on a plum plate, with a cup of green tea and a small bowl of red beans', 'lotus-kitchen')); // Escaped. ?><span class="dish" aria-hidden="true">Mochi trio</span><h3><?php esc_html_e('Desserts', 'lotus-kitchen'); ?></h3><p><?php esc_html_e('Mochi, tiramisu, lava cake.', 'lotus-kitchen'); ?></p></a>
</div>

<div class="wrap visit">
  <div class="sign"><h2><?php esc_html_e('Visit us', 'lotus-kitchen'); ?></h2><p><?php echo esc_html(lotus('address')); ?></p><p><?php echo esc_html(lotus('hours')); ?></p>
    <?php if (lotus_closure_active()) : ?><p class="notice"><?php echo esc_html(lotus('closure')); ?></p><?php endif; ?></div>
  <div class="journal"><h2><?php esc_html_e('From the journal', 'lotus-kitchen'); ?></h2>
    <?php foreach (get_posts(['numberposts' => 3]) as $p) : ?>
      <a class="post-link" href="<?php echo esc_url(get_permalink($p)); ?>"><?php echo esc_html(get_the_title($p)); ?></a>
    <?php endforeach; ?></div>
</div>
<?php get_footer(); ?>
