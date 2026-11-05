<footer class="site-footer"><div class="wrap">
  <div><strong><?php bloginfo('name'); ?></strong><br>© <?php echo esc_html(wp_date('Y')); ?></div>
  <div><strong>Hours</strong><br><?php echo esc_html(lotus('hours')); ?>
    <?php if (lotus_closure_active()) : ?><br><span class="notice"><?php echo esc_html(lotus('closure')); ?></span><?php endif; ?></div>
  <div><strong>Visit</strong><br><?php echo esc_html(lotus('address')); ?></div>
</div></footer>
<?php wp_footer(); ?>
</body></html>
