<?php get_header(); ?>
<main class="content wrap">
<?php if (have_posts()) : while (have_posts()) : the_post(); ?>
  <article <?php post_class(); ?>>
    <h1><?php if (is_singular()) { the_title(); } else { ?><a href="<?php the_permalink(); ?>"><?php the_title(); ?></a><?php } ?></h1>
    <?php if (is_singular()) { the_content(); } else { the_excerpt(); } ?>
  </article>
<?php endwhile; the_posts_pagination(); else : ?>
  <h1><?php esc_html_e('Nothing here yet', 'lotus-kitchen'); ?></h1><p><?php esc_html_e('Check back soon.', 'lotus-kitchen'); ?></p>
<?php endif; ?>
</main>
<?php get_footer(); ?>
