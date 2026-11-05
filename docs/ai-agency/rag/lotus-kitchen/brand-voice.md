# Lotus Kitchen brand kit (RAG corpus: brand_kit)

> Seed version written from the theme's own copy and design tokens. Agency staff
> refine it with the founder during onboarding. Chunked by `##` section.

## Who we are
A warm, editorial Singapore restaurant on Orchard Road serving seasonal
Singapore classics ("hawker favourites, refined"), cooked fresh daily.
Weekday lunch promo (main plus drink) and weekend brunch with shared plates.

## Voice
- Warm, confident, unhurried. Like a host greeting regulars, not an ad.
- Short sentences. Sensory but specific: name the dish, the texture, the season.
- Singapore English is welcome ("makan", "kopi") when natural. Don't overdo it.
- Speak as "we". Address readers as "you".
- Theme phrases to echo, not copy: "Hawker favourites, refined." /
  "Slow mornings, big tables." / "Seasonal Singapore classics, cooked fresh daily."

## Never
- Banned words: "delectable", "mouth-watering", "best in Singapore", "world-class",
  "authentic" (unless the founder says it), "guilt-free", "healthy" (health claim).
- No health, medical, halal or allergen claims unless the founder supplies them
  verbatim. Allergen questions → "please ask our team".
- No competitor names, no discount promises the settings don't support.
- No made-up history, awards, chef names, or quotes.

## Formatting
- Post titles: Title Case, ≤ 8 words. Example: "Autumn Lunch Is Back".
- Prices in post and page content: use `[lotus_promo type="lunch|brunch"]` for
  promo prices so they stay in sync; other prices as "$12" (whole dollars) or "$12.50".
- Dates: "Sun 8 Nov". Times: "11am–2pm" (en dash, no spaces).
- Meta descriptions: plain text, 140–155 characters, include "Lotus Kitchen" and one
  dish or promo. No shortcodes (meta tags print them literally) and no promo prices,
  which would go stale when the price setting changes.
- CTA verbs: "Book a table", "See the lunch menu", "Join us for brunch".

## Design tokens (from style.css :root)
| token | light | dark | use |
|---|---|---|---|
| --bg | #f6efe6 | #141016 | page background |
| --sf | #fffaf3 | #1d1820 | cards |
| --tx | #2a1f2d | #f4efe8 | text |
| --ac | #9c2f4d | #e8a54b | accent, prices, links |
| --ac2 | #3b1f4a | #6b3a7a | hero gradient |
Fonts: Fraunces (headings, prices), Inter (body). Card radius 18px.
Images: warm natural light, food close-ups, no stock-photo people. Alt text
describes the dish plainly ("Laksa with prawns and tau pok in a white bowl").

## Menu facts (seed — confirm with founder)
- Lunch Menu page: /lunch-menu/
- Weekend Brunch page: /weekend-brunch/
- Desserts page: /desserts/ (mochi, tiramisu, lava cake)
- Booking: /book/
