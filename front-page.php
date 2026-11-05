<?php get_header(); ?>
<section class="hero"><div class="wrap">
  <p class="eyebrow"><?php bloginfo('name'); ?></p>
  <h1><?php echo esc_html(lotus('hero_title')); ?></h1>
  <p class="lede"><?php echo esc_html(lotus('hero_sub')); ?></p>
  <a class="btn" href="<?php echo esc_url(lotus_cta_url()); ?>"><?php echo esc_html(lotus('cta_label')); ?></a>
</div></section>

<div class="wrap promos">
  <div class="card"><h3><?php esc_html_e('Weekday Lunch Promo', 'lotus-kitchen'); ?></h3><div class="price"><?php echo esc_html(lotus_price('promo_lunch')); ?></div><p><?php echo esc_html(lotus('promo_lunch_note')); ?></p></div>
  <div class="card"><h3><?php esc_html_e('Weekend Brunch Promo', 'lotus-kitchen'); ?></h3><div class="price"><?php echo esc_html(lotus_price('promo_brunch')); ?></div><p><?php echo esc_html(lotus('promo_brunch_note')); ?></p></div>
</div>

<div class="wrap cards">
  <a class="card" href="<?php echo esc_url(home_url('/lunch-menu/')); ?>"><h3><?php esc_html_e('Lunch Menu', 'lotus-kitchen'); ?></h3><p><?php esc_html_e('Hawker favourites, refined.', 'lotus-kitchen'); ?></p></a>
  <a class="card" href="<?php echo esc_url(home_url('/weekend-brunch/')); ?>"><h3><?php esc_html_e('Weekend Brunch', 'lotus-kitchen'); ?></h3><p><?php esc_html_e('Slow mornings, big tables.', 'lotus-kitchen'); ?></p></a>
  <a class="card" href="<?php echo esc_url(home_url('/desserts/')); ?>"><h3><?php esc_html_e('Desserts', 'lotus-kitchen'); ?></h3><p><?php esc_html_e('Mochi, tiramisu, lava cake.', 'lotus-kitchen'); ?></p></a>
</div>

<div class="wrap visit">
  <div><h2><?php esc_html_e('Visit us', 'lotus-kitchen'); ?></h2><p><?php echo esc_html(lotus('address')); ?></p><p><?php echo esc_html(lotus('hours')); ?></p>
    <?php if (lotus_closure_active()) : ?><p class="notice"><?php echo esc_html(lotus('closure')); ?></p><?php endif; ?></div>
  <div><h2><?php esc_html_e('From the journal', 'lotus-kitchen'); ?></h2>
    <?php foreach (get_posts(['numberposts' => 3]) as $p) : ?>
      <a class="post-link" href="<?php echo esc_url(get_permalink($p)); ?>"><?php echo esc_html(get_the_title($p)); ?></a>
    <?php endforeach; ?></div>
</div>
<?php get_footer(); ?>
