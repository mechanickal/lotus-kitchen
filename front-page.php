<?php get_header(); ?>
<section class="hero"><div class="wrap">
  <p class="eyebrow">Lotus Kitchen</p>
  <h1><?php echo esc_html(lotus('hero_title')); ?></h1>
  <p class="lede"><?php echo esc_html(lotus('hero_sub')); ?></p>
  <a class="btn" href="<?php echo esc_url(lotus_cta_url()); ?>"><?php echo esc_html(lotus('cta_label')); ?></a>
</div></section>

<div class="wrap promos">
  <div class="card"><h3>Weekday Lunch Promo</h3><div class="price"><?php echo esc_html(lotus_price('promo_lunch')); ?></div><p><?php echo esc_html(lotus('promo_lunch_note')); ?></p></div>
  <div class="card"><h3>Weekend Brunch Promo</h3><div class="price"><?php echo esc_html(lotus_price('promo_brunch')); ?></div><p><?php echo esc_html(lotus('promo_brunch_note')); ?></p></div>
</div>

<div class="wrap cards">
  <a class="card" href="<?php echo esc_url(home_url('/lunch-menu/')); ?>"><h3>Lunch Menu</h3><p>Hawker favourites, refined.</p></a>
  <a class="card" href="<?php echo esc_url(home_url('/weekend-brunch/')); ?>"><h3>Weekend Brunch</h3><p>Slow mornings, big tables.</p></a>
  <a class="card" href="<?php echo esc_url(home_url('/desserts/')); ?>"><h3>Desserts</h3><p>Mochi, tiramisu, lava cake.</p></a>
</div>

<div class="wrap visit">
  <div><h2>Visit us</h2><p><?php echo esc_html(lotus('address')); ?></p><p><?php echo esc_html(lotus('hours')); ?></p>
    <?php if (lotus_closure_active()) : ?><p class="notice"><?php echo esc_html(lotus('closure')); ?></p><?php endif; ?></div>
  <div><h2>From the journal</h2>
    <?php foreach (get_posts(['numberposts' => 3]) as $p) : ?>
      <a class="post-link" href="<?php echo esc_url(get_permalink($p)); ?>"><?php echo esc_html(get_the_title($p)); ?></a>
    <?php endforeach; ?></div>
</div>
<?php get_footer(); ?>
