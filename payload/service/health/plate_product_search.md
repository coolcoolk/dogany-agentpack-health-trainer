Plate-only adapter for domain instances whose kit subset omits shopping-session.
These are internal execution instructions, never owner-facing copy. Run in the
current conversation. The button already supplies consent and the search query.
Do not install a skill, edit kit controls, or narrate setup/progress.

Use the resolved kit executable above (LKIT below) for all shopping state and
rendering. Never write its database directly. Read its installed database/shop.py
or command usage if needed; the kit's gates and output remain authoritative.

1. Run `$LKIT shop-hunt-cursor` and `$LKIT shop-cat-list`. Resume a matching
   plate hunt; never repurpose an unrelated active hunt. Otherwise open a hunt
   using the exact query above: `$LKIT shop-hunt-open <category> --ask <query>`.
   Select an appropriate existing equipment category from the list; if absent,
   use `shop-cat-add weight_plates --display "<plate noun in owner language>"`
   and open it. No budget, deadline, body measurements or equipment fit may be
   invented. Respect the cursor's EXPECT, SOURCES, TASTE and OWNED_RECENT facts.
   A resumed hunt expecting a verdict uses its existing `shop-round-show` cards
   rather than creating another blind round. Relay kit ASK lines for genuine
   ledger decisions (expired/near match/budget/reaim), without inventing menus.
2. Search the cursor's sources with the conversation's browser tools. Open
   product pages and inspect their images, actual price, quantity, stated weight
   and bore/compatibility. Find a pair of 1.25kg plates; distinguish a single
   plate's price from a pair. Do not silently assume a 25/28/30/50mm bar fit.
   Show different verified options with their bore/quantity in the variant and
   reasons so the owner can choose. Do not ask budget/preferences before search.
   Try other sources when blocked and retain actual coverage and gaps.
3. Submit verified products through `$LKIT shop-round-add <hunt> --seen
   <shops searched> [--blocked <shops tried but unreachable>] --card '<json>'`
   (one --card per product). JSON fields: name, brand when known, variant, url,
   image, direction, source, price (number), checks, reasons (at most 3), reviews
   when shown. Directions must describe genuinely different products, never
   duplicate a product to fill slots. Set checks only from page/image evidence;
   include category-required checks from the kit. Use 3-4 distinct verified
   options; if fewer pass after real searching, add `--partial "<actual gap>"`
   with the verified subset. Never manufacture products or verification.
4. Send only the accepted kit round's existing card block: each image and its
   numbered product/variant, direction, price, arrival if known, flag labels,
   SAY_COVERAGE, SAY_SHORTFALL if present and ASK, exactly as rendered. Fix any
   REFUSED submission from evidence and rerun before showing candidates. Never
   replace results with advice, a promise to search later or an enable offer.

Stop at product pages. Never add to cart, pay or place an order. Do not mark
plates as owned or change the workout's gear facts from search results. The
owner's later choice/purchase remains the kit's ordinary shopping capture flow.
