#!/usr/bin/env python3
"""Writes the made-up "Tealark" sample site and Search Console export.

    python examples/make_sample.py

Output (deterministic, fixed seed):
    examples/site/**/index.html   33 small HTML pages for a made-up loose-leaf tea shop
    examples/gsc.csv              a made-up Search Console export (query, page, clicks, impressions, position)

Everything here is invented. The shop, the pages and the numbers do not exist.

Planted cases (tests/test_find.py asserts on these):
 1. MISSING LINK: /blog/matcha-latte-recipe/ says "use ceremonial grade matcha" and has no link to
    /blog/ceremonial-vs-culinary-matcha/, which owns that query at about position 9.
 2. ALREADY LINKED: /blog/matcha-whisk-guide/ already links to /blog/how-to-make-matcha/ in the body.
 3. MENTION INSIDE EXISTING LINK: /blog/matcha-caffeine/ links /matcha/ with "matcha green tea powder",
    and "how to make matcha" appears only inside an existing link to /faq/.
 4. BOILERPLATE: the footer link "matcha" to /matcha/ is not a body link.
 5. SELF MENTION: /blog/sencha-guide/ says "sencha" many times; never a suggestion from itself to itself.
 6. OWNERSHIP: the query "oolong tea" has rows for /oolong-tea/ (owner) and /blog/oolong-vs-green-tea/.
 7. ORPHAN: /blog/peppermint-tea/ has no body inlinks.
 8. HUB GAP: /blog/kyusu-teapot-guide/ does not link to the hub /teaware/.
 9. STUFFING: /blog/rooibos-guide/ repeats "rooibos tea" 25+ times in about 500 words.
10. NOINDEX: /blog/old-tea-sale/ is noindex and mentions phrases.
11. UNMATCHED: /blog/deleted-post/ is in gsc.csv but not on the site. Some rows use URL variants
    (http, no www, utm parameter, no trailing slash, upper case host) that must merge.
"""
import csv
import html
import math
import random
import re
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = HERE / "site"
BASE = "https://www.example.com"

NAV = [("/", "Home"), ("/matcha/", "Matcha"), ("/green-tea/", "Green tea"), ("/oolong-tea/", "Oolong"),
       ("/teaware/", "Teaware"), ("/herbal-tea/", "Herbal")]

BANK = {
    "matcha": [
        "Matcha is made from shade grown leaves that are steamed, dried and ground to a fine green dust. The bright colour comes from chlorophyll, which builds up when the plants are covered for a few weeks before harvest.",
        "Keep the tin in a cool dark cupboard and seal it after every use. Opened powder is best used within a couple of months, because air dulls both the colour and the sweet grassy taste.",
        "Sift the powder into the bowl first so there are no lumps. Use water that is hot but not boiling, around 75 degrees Celsius, and whisk in a quick zigzag until a fine foam forms.",
        "Buy from a seller that names the farm and the harvest date. A lively green colour and a sweet smell are good signs, while a dull yellow powder has usually been sitting too long.",
        "Cheaper powders are often made from older leaves, which taste flat and bitter. Look for a fine texture that feels like talc between your fingers.",
        "Matcha settles quickly, so stir the bowl again before you take the last sips. A wide bowl gives you room to whisk without spilling.",
        "The leaves for matcha are called tencha before they are ground. Stone mills turn slowly so the powder does not heat up and lose its aroma.",
        "A small amount of powder goes a long way. One teaspoon is enough for a bowl, and a tin lasts for weeks if you drink one bowl a day.",
    ],
    "green": [
        "Green leaves are heated soon after picking to stop oxidation, which keeps the leaf bright and the flavour fresh. Japanese teas are usually steamed, while Chinese teas are often pan fired.",
        "Use fresh water and let the kettle rest for a minute before pouring. Water that is too hot burns the leaf and brings out bitterness, so a short wait makes a sweeter cup.",
        "Most leaves can be steeped two or three times. Each infusion tastes a little different, so keep tasting as you go.",
        "Keep leaves in an airtight tin away from light and strong smells. Fresh leaves smell sweet and grassy, and old ones smell flat or like hay.",
        "Rinse the leaves briefly if they look dusty, then pour off the water. This also helps the tight leaves begin to open.",
        "Japanese growers shade some fields and leave others in full sun. The shaded leaf is sweeter and softer, while the sun grown leaf is crisp and grassy.",
        "Spring picking gives the most tender leaf and the sweetest flavour. Later harvests are stronger and cost less.",
        "A glass cup lets you watch the leaves open. Fine green leaves sink slowly and unfurl as they soak.",
    ],
    "oolong": [
        "Oolong leaves are bruised on purpose and left to oxidise part of the way, somewhere between green and black. That gives the leaf a wide range of flavours, from floral and creamy to toasty and deep.",
        "Rolled leaves open slowly in hot water, so expect to steep the same leaves many times. Use plenty of leaf for the size of the pot and keep the steeps short.",
        "The best leaves come from high mountain gardens in Taiwan and the Wuyi hills in China. Cool nights and mist slow the growth of the plant and make the leaf sweeter.",
        "Smell the empty warm cup after you pour. The scent that clings to the cup often tells you more than the first sip does.",
        "Mountain gardens give a floral edge, while lowland gardens give a rounder, fuller leaf. Both can make a lovely cup if the maker knows the leaf.",
        "Tight rolled leaves look like little pearls when dry. They swell to three or four times their size once they have soaked.",
        "Some oolongs are baked after oxidation to dry them and add a toasty note. The baking can be light or heavy, and it changes the colour of the liquor from gold to amber.",
        "Pour off the first rinse and keep the leaves warm in the lidded pot. The aroma of the wet leaf will rise as the leaves wake up.",
    ],
    "teaware": [
        "Good teaware does not need to be expensive, but it should pour cleanly and feel balanced in the hand. A lid that fits well keeps the heat in and the aroma where it belongs.",
        "Rinse every piece with hot water before you start. Warm clay and porcelain keep the brew at an even heat and wake up the leaves.",
        "Wash unglazed pieces by hand with plain water and no soap, because the clay can soak up scents. Let each piece dry fully with the lid off before you put it away.",
        "Start with one pot and learn it well. A single pot that you use every day will teach you more than a shelf of pieces you rarely touch.",
        "Thin porcelain heats quickly and shows the colour of the liquor. Thick clay holds the heat for longer and softens the taste.",
        "Check the spout before you buy. A good spout pours in a clean arc and does not drip when you stop.",
        "Choose a size that matches how you drink. A small pot suits one person, and a larger pot suits a table of friends.",
        "Keep a tray under your pot to catch spills. A bamboo or wooden tray also gives the setup a tidy look.",
    ],
    "herbal": [
        "Herbal infusions are made from flowers, leaves, roots and seeds rather than the tea plant. That is why they taste so different from black or green teas and why they suit the evening.",
        "Pour freshly boiled water over the herbs, cover the cup and wait at least five minutes. A lid traps the fragrant oils that would otherwise drift away with the steam.",
        "Dried herbs lose their scent over time, so buy small amounts and keep them in a sealed jar. If the colour has faded to brown the blend is past its best.",
        "Taste first and add honey or lemon only if you need them. Most herbs are naturally sweet or cooling enough to drink plain.",
        "Fresh herbs make a milder infusion than dried ones, so use a larger handful. Bruise the leaves lightly to release the oils.",
        "Many herbal blends are naturally sweet, which makes them a good swap for sugary drinks. Try them iced in summer.",
        "Check the label if you are pregnant or take medicine. Some herbs are not suited to everyone.",
        "A good blend smells strongly of the herbs inside it. If the tin smells of dust, the herbs are old.",
    ],
    "shop": [
        "Every order is packed by hand in a small warehouse. We seal each tin on the day it ships so the leaf arrives fresh.",
        "If anything is not right with your order, write to us and we will make it right. Most replies go out the same day.",
    ],
}

# slug -> (cluster, title, h1, paragraphs). {/url/|text} is a body link.
PAGES = {}


def page(path, cluster, title, h1, paras, **kw):
    PAGES[path] = dict(cluster=cluster, title=title, h1=h1, paras=paras, **kw)


page("/", "shop", "Tealark | Loose Leaf Tea Online", "Loose leaf tea, shipped fresh", [
    "Tealark is a small tea shop that sells loose leaf tea online from family farms. Every tin is packed to order and sent within two days.",
    "Browse {/matcha/|our matcha range}, the {/green-tea/|green teas}, the {/oolong-tea/|oolongs} and the {/herbal-tea/|herbal blends}. If you are setting up a first pot, start with {/teaware/|teaware}.",
    "Read {/about/|about the shop} or check {/shipping/|shipping times} before you order.",
])
page("/about/", "shop", "About Tealark", "About Tealark", [
    "Tealark started as a market stall with a handful of teas. Today we work with about thirty small farms and taste every batch ourselves.",
    "We pay farms a fair price and tell you where each tea was grown. Our team is small and answers every message.",
    "Questions about delivery go on the {/shipping/|shipping page}. You can also go back to the {/|Tealark home page}.",
], og_only=True)
page("/shipping/", "shop", "Shipping and Delivery | Tealark", "Shipping and delivery", [
    "Orders ship within two business days. Tracked delivery takes three to six days inside the country.",
    "Parcels are packed flat so they fit through a letterbox. Large orders travel in a small box with paper padding.",
    "Learn more {/about/|about us} or return to the {/|Tealark home page}.",
], bare=True)
page("/faq/", "shop", "Tea Questions and Answers | Tealark", "Tea questions and answers", [
    "Here is how to store loose leaf tea: keep it in an airtight tin in a cool dark cupboard, away from spices and sunlight. Most teas stay fresh for about a year.",
    "Can I return opened tea? Yes, within thirty days, as long as you tell us what was wrong with it.",
    "Looking for a caffeine free tea? Herbal blends have none, and the rest vary by tea.",
    "We answer every question that comes in through the contact form.",
])
page("/shop/ceremonial-matcha-50g/", "matcha", "Ceremonial Matcha 50g Tin | Tealark", "Ceremonial matcha, 50g tin", [
    "Our ceremonial grade matcha comes from a single farm near Uji. Each 50g tin makes about 25 bowls.",
    "Buy ceremonial matcha when you want a smooth, sweet bowl with no bitterness. It also works well in a latte.",
    "Not sure which grade to pick? Read {/blog/ceremonial-vs-culinary-matcha/|ceremonial vs culinary matcha: the difference}.",
    "More from the range: {/matcha/|all our matcha}.",
], bank=[0, 1])
page("/shop/starter-teaware-set/", "teaware", "Starter Teaware Set | Tealark", "Starter teaware set", [
    "The starter set has a gaiwan, a small pitcher and four cups. It is a tea starter set for anyone who wants to try loose leaf tea without buying a shelf of gear.",
    "Many people also want a teapot and cups set for the table. The cups hold about 60 ml, which suits strong brews.",
    "Browse {/teaware/|the full shop range} for more pieces.",
], bank=[0, 3])

# ---- matcha
page("/matcha/", "matcha", "Matcha Powder: Ceremonial and Culinary | Tealark", "Matcha", [
    "Matcha powder is the whole leaf ground to a fine green dust, so you drink the leaf instead of steeping it. We stock a ceremonial matcha for bowls and a culinary one for baking.",
    "New to it? Start with {/blog/how-to-make-matcha/|our step by step guide} and the {/blog/matcha-whisk-guide/|bamboo whisk guide}.",
    "Looking for the difference between grades? Read {/blog/ceremonial-vs-culinary-matcha/|Ceremonial vs Culinary Matcha}. For a milky drink try the {/blog/matcha-latte-recipe/|matcha latte recipe}, and for the caffeine question see {/blog/matcha-caffeine/|how much caffeine is in matcha}.",
    "You can buy matcha in a {/shop/ceremonial-matcha-50g/|50g tin} straight from the shop.",
], bank=[0, 3])
page("/blog/how-to-make-matcha/", "matcha", "How to Make Matcha at Home | Tealark", "How to make matcha", [
    "Learning how to make matcha takes about two minutes once you have the right tools. You need a bowl, a bamboo whisk and a small sieve.",
    "Wondering how to make matcha at home without a whisk? A small milk frother works in a pinch, though the foam is a little coarser.",
    "Add two scoops of powder and a splash of hot water. A proper {/blog/matcha-whisk-guide/|bamboo whisk} makes the foam lighter and is worth buying.",
    "Use the ceremonial grade for a plain bowl, because the flavour is sweeter and smoother. If you prefer a milky drink, try our matcha latte recipe once you have the basic bowl right.",
    "For more on the powder itself, see our {/matcha/|matcha guide}.",
], bank=[2, 1])
page("/blog/ceremonial-vs-culinary-matcha/", "matcha", "Ceremonial vs Culinary Matcha: What Is the Difference? | Tealark", "Ceremonial vs culinary matcha", [
    "Ceremonial vs culinary matcha comes down to the leaf and how it is used. Ceremonial grade matcha is made from the youngest leaves and is meant to be whisked with water and drunk plain.",
    "Culinary grade matcha is stronger and a little bitter, which helps it stand up to milk, sugar and flour. Use it in baking, smoothies and a matcha latte.",
    "If you only buy one tin, pick the ceremonial one, because you can still use it in a latte. See our {/shop/ceremonial-matcha-50g/|50g tin}.",
    "For the full steps, read {/blog/how-to-make-matcha/|how to make matcha}. The {/matcha/|matcha powder range} has both grades.",
], bank=[1, 3])
page("/blog/matcha-latte-recipe/", "matcha", "Matcha Latte Recipe: Hot or Iced | Tealark", "Matcha latte recipe", [
    "This matcha latte recipe takes five minutes and needs only three things: powder, milk and a little sweetener. You can serve it hot or over ice.",
    "Whisk one teaspoon of powder with a splash of hot water until smooth. Use ceremonial grade matcha for the best colour, and sift it first so it blends cleanly.",
    "An iced matcha latte is the same drink poured over ice. Add the milk last so the layers stay clean, and a matcha whisk gives the best foam.",
    "Want to know the caffeine in a cup like this? We cover it in {/blog/matcha-caffeine/|our caffeine guide}. For more ideas see {/matcha/|more matcha ideas}.",
], bank=[2, 0])
page("/blog/matcha-whisk-guide/", "matcha", "Matcha Whisk Guide: Choosing and Caring for a Chasen | Tealark", "Matcha whisk guide", [
    "A matcha whisk, or chasen, is carved from a single piece of bamboo. The fine tines break up lumps and add air, which gives the bowl its foam.",
    "New to all this? Read {/blog/how-to-make-matcha/|how to make matcha} before you buy anything else.",
    "A bamboo whisk for matcha should be soaked in warm water for ten seconds before use. This softens the tines so they do not snap.",
    "After use, rinse the whisk under warm water and let it dry on a holder. Never use soap. A whisk also helps with a matcha latte recipe, where you want a smooth, foamy drink.",
    "See our {/matcha/|matcha powder} for the tin that goes with it.",
], bank=[2, 0])
page("/blog/matcha-caffeine/", "matcha", "How Much Caffeine in Matcha? | Tealark", "How much caffeine is in matcha?", [
    "How much caffeine in matcha depends on the grade and on how much powder you use. A typical bowl made with one teaspoon holds about 35 milligrams.",
    "That is less than a cup of coffee, and the effect feels calmer. Matcha vs coffee caffeine comparisons often miss the amino acid theanine, which slows the release of caffeine.",
    "Most people enjoy {/matcha/|matcha green tea powder} in the morning. Because you drink the whole leaf, you take in more than you would from steeped tea.",
    "Like other green tea benefits, the calm focus comes from theanine. If you want none at all, pick a herbal blend instead.",
    "Questions about preparation? See our {/faq/|how to make matcha FAQ} for quick answers.",
], bank=[1, 3])

# ---- green tea
page("/green-tea/", "green", "Green Tea: Loose Leaf Sencha, Gyokuro and More | Tealark", "Green tea", [
    "Green tea is the most varied tea family we sell. Loose leaf green tea gives you the full leaf, which unfurls in the pot and tastes far fresher than a bag.",
    "Our favourites are the grassy {/blog/sencha-guide/|sencha}, the rich shaded {/blog/gyokuro-guide/|gyokuro} and the sweet pan fired teas from China. Read the {/blog/green-tea-benefits/|green tea benefits} and the right {/blog/green-tea-brewing-temperature/|brewing temperature}.",
    "Wondering what the best green tea is for you? Start with sencha and work outwards.",
], bank=[0, 2])
page("/blog/sencha-guide/", "green", "Sencha Guide: Japan's Everyday Green Tea | Tealark", "Sencha guide", [
    "Sencha tea is the everyday tea of Japan. Sencha is steamed, rolled and dried, which gives it a bright grassy taste and a clean finish.",
    "So what is sencha compared with other teas? Sencha is grown in full sun, while gyokuro tea is shaded for weeks before harvest, which makes it sweeter.",
    "Brew sencha at 70 to 80 degrees Celsius. The right green tea brewing temperature keeps it sweet, and a second steep is usually even better.",
    "Sencha green tea also makes a good iced tea. Back to all {/green-tea/|green tea}.",
], bank=[0, 3])
page("/blog/gyokuro-guide/", "green", "Gyokuro Guide: Shade Grown Green Tea | Tealark", "Gyokuro guide", [
    "Gyokuro tea is a shade grown Japanese tea with a deep savoury sweetness. The plants are covered for about three weeks before picking.",
    "What is gyokuro best for? Slow, small cups. Use water around 50 to 60 degrees, a lower green tea brewing temperature than for sencha tea, and steep for two minutes.",
    "The shade also explains why matcha and gyokuro taste alike. Both are grown under cover.",
    "Return to {/green-tea/|our green tea range}.",
], bank=[1, 2])
page("/blog/green-tea-brewing-temperature/", "green", "Green Tea Brewing Temperature Guide | Tealark", "Green tea brewing temperature", [
    "Green tea brewing temperature matters more than almost anything else. Water that is too hot makes the cup bitter and flat.",
    "As a rule, use water at 75 to 80 degrees. The water temperature for green tea can go up to 85 for sturdier leaves like roasted bancha.",
    "How long to steep green tea? One to two minutes is plenty. Shorter steeps give a sweeter cup.",
    "Delicate teas like gyokuro tea want cooler water still. A good dial helps, see {/blog/tea-kettle-temperature/|our gear notes}. Back to {/green-tea/|green tea}.",
], bank=[0, 2])
page("/blog/green-tea-benefits/", "green", "Green Tea Benefits: What the Research Says | Tealark", "Green tea benefits", [
    "The main green tea benefits come from catechins, a group of antioxidants found in the leaf. Green tea antioxidants are higher in fresh, lightly processed leaves.",
    "So is green tea good for you? In moderate amounts, yes, and it is a gentle swap for sugary drinks. It does contain caffeine, so go easy in the evening or choose a {/herbal-tea/|herbal alternative}.",
    "Matcha has even more of these compounds, because you drink the whole leaf. Check how much caffeine in matcha before you drink it late. Fresh green leaves keep the most catechins.",
    "Fresh sencha and gyokuro keep the most catechins. For daily drinking pick a good loose leaf green tea and brew it gently. See {/green-tea/|all green teas}.",
], bank=[3, 1])

# ---- oolong
page("/oolong-tea/", "oolong", "Oolong Tea: Tieguanyin, Roasted and Mountain Oolong | Tealark", "Oolong tea", [
    "Oolong tea sits between green and black tea, with a flavour range wider than any other family. Our loose leaf oolong list runs from light floral to deep roast.",
    "Try the floral {/blog/tieguanyin-guide/|tieguanyin}, the toasty {/blog/roasted-oolong/|roasted oolong} or learn the {/blog/gongfu-brewing-oolong/|gongfu method}. Wondering how it differs from green? See {/blog/oolong-vs-green-tea/|oolong vs green tea}.",
    "You can buy oolong tea by the tin or in sampler sets.",
], bank=[0, 1])
page("/blog/tieguanyin-guide/", "oolong", "Tieguanyin Guide: Iron Goddess Oolong | Tealark", "Tieguanyin guide", [
    "Tieguanyin tea, also spelled tie guan yin, is a famous oolong from Anxi in China. Its name means iron goddess of mercy.",
    "Light tieguanyin is floral and creamy, while the roasted style is darker and nutty. Our {/blog/roasted-oolong/|roasted oolong guide} explains the second style.",
    "Brew it in a small pot with many short steeps. The gongfu cha oolong method suits rolled leaves well.",
    "Looking for the wider family? See {/oolong-tea/|oolong tea}.",
], bank=[2, 0])
page("/blog/roasted-oolong/", "oolong", "Roasted Oolong Tea: Dark Roast Guide | Tealark", "Roasted oolong guide", [
    "Roasted oolong tea is baked over charcoal or in an oven for hours. The roast adds notes of toast, caramel and dried fruit.",
    "A dark roast oolong keeps well and can improve with age. It is also gentle on the stomach compared with fresh green tea.",
    "If you like the lighter side, read about {/blog/tieguanyin-guide/|tieguanyin}. For the method, see how to brew oolong tea in our brewing guide.",
    "Back to {/oolong-tea/|oolong tea}.",
], bank=[3, 1])
page("/blog/gongfu-brewing-oolong/", "oolong", "Gongfu Brewing for Oolong Tea | Tealark", "Gongfu brewing for oolong", [
    "How to brew oolong tea well? Use the gongfu method: lots of leaf, a small vessel and many short steeps.",
    "Gongfu cha oolong brewing starts with a rinse. Pour hot water over the leaves, pour it off, and then steep for 20 seconds.",
    "A {/blog/gaiwan-how-to-use/|gaiwan} is the easiest vessel to start with, and a yixing teapot also works. Not sure about leaf? Try {/blog/roasted-oolong/|roasted oolong}.",
    "More in {/oolong-tea/|our oolong tea selection}.",
], bank=[1, 2])
page("/blog/oolong-vs-green-tea/", "oolong", "Oolong vs Green Tea: Which Should You Drink? | Tealark", "Oolong vs green tea", [
    "Oolong vs green tea is a choice between two lightly processed teas. Green tea is not oxidised at all, while oolong tea is partly oxidised.",
    "Is oolong healthier than green tea? Both contain antioxidants, so the better pick is the one you will drink every day. Oolong has a little less caffeine than a typical green tea.",
    "Compare {/blog/sencha-guide/|sencha}, a classic green, with a {/blog/roasted-oolong/|roasted oolong}.",
    "See all {/oolong-tea/|oolong tea}.",
], bank=[0, 3])

# ---- teaware
page("/teaware/", "teaware", "Teaware: Teapots, Gaiwans and Tea Sets | Tealark", "Teaware", [
    "Our teaware range covers everything you need to brew loose leaf tea well. A good tea set is the simplest upgrade you can make to your daily cup.",
    "Browse the clay {/blog/yixing-teapot-guide/|yixing teapots}, the side handled {/blog/kyusu-teapot-guide/|kyusu} and the {/blog/gaiwan-how-to-use/|gaiwan}. New to all this? The {/shop/starter-teaware-set/|starter set} has a bit of everything.",
    "A variable temperature kettle takes the guesswork out of brewing. A loose leaf teapot with a built in filter is the other easy win.",
], bank=[0, 3])
page("/blog/yixing-teapot-guide/", "teaware", "Yixing Teapot Guide: Choosing and Seasoning | Tealark", "Yixing teapot guide", [
    "A yixing teapot is made from purple clay found near the city of Yixing in China. The clay is porous, so each pot slowly takes on the character of the tea you brew in it.",
    "Pick one tea for each pot. A yixing clay teapot used for roasted oolong will carry that scent for years, so do not switch to green tea.",
    "How to season yixing teapot clay: rinse it, simmer it with leaves, and let it rest. See also our {/blog/gaiwan-how-to-use/|gaiwan guide}.",
    "Compare it with a Japanese {/blog/kyusu-teapot-guide/|kyusu}. Back to {/teaware/|teaware}.",
], bank=[1, 2])
page("/blog/kyusu-teapot-guide/", "teaware", "Kyusu Teapot Guide: Japanese Side Handle Pots | Tealark", "Kyusu teapot guide", [
    "A kyusu teapot has a handle at a right angle to the spout, which makes pouring small cups easy. It is the classic Japanese teapot for green teas.",
    "Many have a built in mesh filter, so fine leaves like {/blog/sencha-guide/|sencha} do not clog it. Choose a pot sized for two or three cups.",
    "The same clay story applies here as for a yixing teapot, but kyusu are often glazed inside, so they do not hold scent.",
], bank=[0, 3])
page("/blog/gaiwan-how-to-use/", "teaware", "How to Use a Gaiwan | Tealark", "How to use a gaiwan", [
    "How to use a gaiwan is simpler than it looks. A gaiwan is a lidded bowl with a saucer, and you pour straight from it.",
    "Tilt the lid and hold the rim with your thumb and two fingers. Strain through the gap and pour into a pitcher.",
    "It suits delicate teas like tieguanyin tea, where you want to watch the leaf open.",
    "Also see our {/teaware/|teaware range}.",
], bank=[1, 3])
page("/blog/tea-kettle-temperature/", "teaware", "Tea Kettle with Temperature Control: Is It Worth It? | Tealark", "Tea kettle with temperature control", [
    "A tea kettle with temperature control lets you set the water exactly. It saves you waiting and guessing.",
    "A variable temperature kettle heats to 70, 80, 90 or 100 degrees. That covers most teas, from green to oolong.",
    "If you brew often, the extra cost pays off quickly. Pair the kettle with a sturdy teapot, a gaiwan and a tray, and rinse the pot with hot water first.",
    "Pick one with a keep warm mode, and see {/teaware/|our full range}.",
], bank=[0, 1])

# ---- herbal
page("/herbal-tea/", "herbal", "Herbal Tea: Caffeine Free Blends | Tealark", "Herbal tea", [
    "Herbal tea is made from flowers, leaves and roots, not from the tea plant. Our herbal tea blends are caffeine free, so they suit the evening.",
    "Start with calming {/blog/chamomile-guide/|chamomile}, the sweet red {/blog/rooibos-guide/|rooibos} or our guide to {/blog/caffeine-free-tea/|caffeine free tea}.",
    "Wondering about the best herbal tea? It depends on your mood: chamomile to wind down, ginger to warm up.",
], bank=[0, 1])
page("/blog/chamomile-guide/", "herbal", "Chamomile Tea Guide | Tealark", "Chamomile tea guide", [
    "Chamomile tea is made from dried daisy like flowers and tastes of apple and honey. It has been a bedtime drink for centuries.",
    "Chamomile tea benefits include a mild calming effect, but the research on sleep is mixed. Does chamomile tea help sleep? It may help you relax, which is a good start.",
    "For a minty change, blend it with peppermint tea. The two are a classic pair. Back to {/herbal-tea/|herbal tea}.",
], bank=[2, 3])
page("/blog/rooibos-guide/", "herbal", "Rooibos Tea Guide | Tealark", "Rooibos guide", [
    "Rooibos tea is a red South African herbal infusion. What is rooibos? It is the needle like leaf of a shrub that grows only in the Cederberg hills. Rooibos tea is naturally sweet and has no caffeine. Like other herbal infusions it suits the evening.",
    "Rooibos tea is also called red bush tea. Rooibos tea tastes of honey and wood. Rooibos tea is low in tannin, so it does not turn bitter. Rooibos tea is easy to brew. Rooibos tea can steep for ten minutes. Rooibos tea goes well with milk.",
    "Many people love rooibos tea in the evening. Rooibos tea is a good first herbal drink. Rooibos tea works hot or iced. Rooibos tea keeps well in a sealed tin. Rooibos tea is cheap and filling. Rooibos tea suits children and adults alike.",
    "Rooibos tea has a long shelf life. Rooibos tea blends with vanilla. Rooibos tea blends with orange peel. Rooibos tea blends with cinnamon. Rooibos tea is a popular choice for a caffeine free tea routine. Rooibos tea is smooth. Rooibos tea is warm.",
    "Rooibos tea is brewed in a big pot. Rooibos tea can be reheated. Rooibos tea is simple. Rooibos tea is friendly. Rooibos tea is a safe gift. Rooibos tea is on our shelves all year. Rooibos tea is loved by our team. Rooibos tea is worth a try.",
    "Rooibos tea is a favourite in cafes across the country. Rooibos tea can be served with a slice of lemon. Rooibos tea can be sweetened with honey. Rooibos tea can be chilled in the fridge overnight. Rooibos tea stays pleasant for hours. Rooibos tea is gentle on the stomach.",
    "Rooibos tea is part of the wider world of {/herbal-tea/|herbal tea}. Rooibos tea is sold by the tin. Rooibos tea is sold by the sample. Rooibos tea is our best seller in winter.",
], bank=[1, 3])
page("/blog/peppermint-tea/", "herbal", "Peppermint Tea: Benefits and How to Brew | Tealark", "Peppermint tea", [
    "Peppermint tea is made from the dried leaves of the mint plant. It tastes cool and fresh and has no caffeine.",
    "Peppermint tea benefits include easing a heavy stomach after dinner. Many people drink a cup after a big meal.",
    "Use one teaspoon of leaf per cup and cover the cup while it steeps. Back to {/herbal-tea/|herbal tea}.",
], bank=[0, 2])
page("/blog/caffeine-free-tea/", "herbal", "Caffeine Free Tea: What to Drink Instead | Tealark", "Caffeine free tea", [
    "Caffeine free tea is any drink that does not come from the tea plant. That includes {/blog/rooibos-guide/|rooibos}, chamomile and mint.",
    "If you want a tea without caffeine for the evening, pick herbal. Decaffeinated black and green teas still hold a trace, so the best decaf tea is often a herbal one.",
    "Peppermint tea is a good first choice, and it is easy to brew.",
    "See all our {/herbal-tea/|herbal tea}.",
], bank=[3, 2])

page("/blog/old-tea-sale/", "shop", "Old Tea Sale | Tealark", "Old tea sale", [
    "Our old tea sale ended last year. It offered ceremonial grade matcha and green tea at a lower price.",
    "Try the matcha latte recipe and the oolong tea guide while you wait for the next sale.",
], noindex=True)


# ------------------------------------------------------------------ html
def render_paras(paras):
    out = []
    for p in paras:
        t = html.escape(p, quote=False)
        t = re.sub(r"\{(/[^|}]*)\|([^}]*)\}", r'<a href="\1">\2</a>', t)
        out.append("      <p>%s</p>" % t)
    return "\n".join(out)


def build_page(path, d, counters):
    paras = list(d["paras"])
    bank = BANK[d["cluster"]]
    i = counters.get(d["cluster"], 0)
    counters[d["cluster"]] = i + 1
    if len(bank) >= 8:
        chosen = [bank[(i + o) % 8] for o in (0, 2, 3, 5)]
    else:
        chosen = []
    # filler paragraphs from the cluster bank, spread through the page
    n = len(paras)
    spots = [1, 1 + n // 3, 1 + (2 * n) // 3, n + 1][: len(chosen)]
    out, ci = [], 0
    for pos, p in enumerate(paras):
        out.append(p)
        while ci < len(chosen) and spots[ci] == pos + 1:
            out.append(chosen[ci])
            ci += 1
    out.extend(chosen[ci:])
    paras = out
    url = BASE + path
    head = ["<meta charset=\"utf-8\">", "<title>%s</title>" % html.escape(d["title"], quote=False),
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"]
    if d.get("noindex"):
        head.append('<meta name="robots" content="noindex, follow">')
    if d.get("og_only"):
        head.append('<meta property="og:url" content="%s">' % url)
    elif not d.get("bare"):
        head.append('<link rel="canonical" href="%s">' % url)
    head.append("<style>body{font-family:sans-serif}</style>")
    nav = " ".join('<a href="%s">%s</a>' % (h, t) for h, t in NAV)
    return """<!doctype html>
<html lang="en">
<head>
  %s
</head>
<body>
  <header>
    <nav>%s</nav>
  </header>
  <main>
    <article>
      <h1>%s</h1>
%s
    </article>
  </main>
  <footer>
    <p><a href="/about/">About</a> | <a href="/shipping/">Shipping</a> | <a href="/faq/">FAQ</a> | <a href="/matcha/">matcha</a></p>
    <form action="/subscribe" method="post"><label>Email <input name="email"></label> <button>Join the list</button></form>
  </footer>
  <script>var tracking = "not text";</script>
</body>
</html>
""" % ("\n  ".join(head), nav, html.escape(d["h1"], quote=False), render_paras(paras))


def write_site(dest=None):
    site = Path(dest) / "site" if dest else SITE
    if site.exists():
        shutil.rmtree(site)
    counters = {}
    for path, d in PAGES.items():
        rel = site / path.strip("/") / "index.html" if path != "/" else site / "index.html"
        rel.parent.mkdir(parents=True, exist_ok=True)
        rel.write_text(build_page(path, d, counters), encoding="utf-8")


# ------------------------------------------------------------------ gsc
# page -> [(query, impressions, position)]
G = {
    "/": [("loose leaf tea online", 1200, 12.0), ("tealark", 3000, 1.1), ("tealark tea", 900, 1.3)],
    "/about/": [("tealark about", 150, 1.4), ("tealark", 300, 1.2)],
    "/shipping/": [("tealark shipping", 200, 1.5)],
    "/faq/": [("how to store loose leaf tea", 700, 13.0), ("tealark faq", 90, 1.6)],
    "/shop/ceremonial-matcha-50g/": [("buy ceremonial matcha", 500, 7.0), ("ceremonial grade matcha", 120, 14.0), ("tealark matcha tin", 140, 1.7)],
    "/shop/starter-teaware-set/": [("tea starter set", 600, 9.0), ("teapot and cups set", 450, 12.0)],
    "/matcha/": [("matcha", 15000, 21.0), ("matcha powder", 5200, 6.1), ("buy matcha", 2400, 8.5), ("matcha green tea powder", 700, 11.0), ("tealark matcha", 800, 1.4)],
    "/blog/how-to-make-matcha/": [("how to make matcha", 4100, 7.4), ("how to make matcha at home", 600, 9.0), ("make matcha without whisk", 380, 12.0)],
    "/blog/ceremonial-vs-culinary-matcha/": [("ceremonial grade matcha", 1500, 9.1), ("ceremonial vs culinary matcha", 800, 6.0), ("culinary grade matcha", 450, 11.0)],
    "/blog/matcha-latte-recipe/": [("matcha latte recipe", 3200, 8.0), ("iced matcha latte", 2100, 10.5), ("how to make a matcha latte", 700, 14.0)],
    "/blog/matcha-whisk-guide/": [("matcha whisk", 1800, 6.5), ("bamboo whisk for matcha", 500, 9.0), ("chasen", 300, 12.0)],
    "/blog/matcha-caffeine/": [("how much caffeine in matcha", 2600, 9.0), ("matcha vs coffee caffeine", 700, 13.0)],
    "/green-tea/": [("green tea", 22000, 14.0), ("loose leaf green tea", 1800, 7.0), ("best green tea", 900, 9.0)],
    "/blog/sencha-guide/": [("sencha tea", 2800, 6.2), ("what is sencha", 900, 8.0), ("sencha green tea", 700, 10.0)],
    "/blog/gyokuro-guide/": [("gyokuro tea", 1500, 7.0), ("what is gyokuro", 500, 10.0), ("shade grown green tea", 300, 12.0)],
    "/blog/green-tea-brewing-temperature/": [("green tea brewing temperature", 1900, 5.8), ("water temperature for green tea", 1100, 8.0), ("how long to steep green tea", 1400, 9.5)],
    "/blog/green-tea-benefits/": [("green tea benefits", 5200, 7.2), ("is green tea good for you", 1700, 11.0), ("green tea antioxidants", 600, 13.0)],
    "/oolong-tea/": [("oolong tea", 9000, 8.8), ("loose leaf oolong", 800, 9.0), ("buy oolong tea", 700, 12.0)],
    "/blog/tieguanyin-guide/": [("tieguanyin tea", 1700, 6.0), ("tie guan yin", 1100, 8.0), ("iron goddess tea", 600, 11.0)],
    "/blog/roasted-oolong/": [("roasted oolong tea", 1400, 7.0), ("dark roast oolong", 500, 10.0)],
    "/blog/gongfu-brewing-oolong/": [("how to brew oolong tea", 2200, 8.5), ("gongfu cha oolong", 900, 9.0)],
    "/blog/oolong-vs-green-tea/": [("oolong vs green tea", 1500, 6.5), ("oolong tea", 2500, 12.0), ("is oolong healthier than green tea", 400, 13.0)],
    "/teaware/": [("teaware", 8000, 15.0), ("tea set", 4000, 9.0), ("loose leaf teapot", 600, 11.0)],
    "/blog/yixing-teapot-guide/": [("yixing teapot", 3100, 6.0), ("yixing clay teapot", 900, 9.0), ("how to season yixing teapot", 700, 11.0)],
    "/blog/kyusu-teapot-guide/": [("kyusu teapot", 1600, 7.0), ("japanese teapot", 2400, 10.5)],
    "/blog/gaiwan-how-to-use/": [("how to use a gaiwan", 2000, 5.5), ("gaiwan", 3600, 12.0)],
    "/blog/tea-kettle-temperature/": [("tea kettle with temperature control", 1500, 8.0), ("variable temperature kettle", 900, 10.0)],
    "/herbal-tea/": [("herbal tea", 14000, 16.0), ("best herbal tea", 1600, 8.0), ("herbal tea blends", 500, 11.0)],
    "/blog/chamomile-guide/": [("chamomile tea", 6000, 9.5), ("chamomile tea benefits", 1200, 7.0), ("does chamomile tea help sleep", 900, 10.0)],
    "/blog/rooibos-guide/": [("rooibos tea", 3400, 8.0), ("what is rooibos", 800, 9.0), ("red bush tea", 500, 12.0)],
    "/blog/peppermint-tea/": [("peppermint tea", 5000, 11.0), ("peppermint tea benefits", 800, 9.0)],
    "/blog/caffeine-free-tea/": [("caffeine free tea", 2700, 6.8), ("best decaf tea", 600, 13.0), ("tea without caffeine", 500, 10.0)],
    "/blog/old-tea-sale/": [("tea sale", 300, 9.0)],
    "/blog/deleted-post/": [("tea cleanse plan", 1200, 7.0), ("tea detox", 800, 9.0)],
}


def ctr(pos):
    return 0.3 * math.exp(-0.28 * (pos - 1))


def write_gsc(dest=None):
    rng = random.Random(2026)
    rows = []
    for path in sorted(G):
        for q, impr, pos in G[path]:
            parts = [(impr, pos)]
            if impr >= 800:  # two rows for the same query and page, like a device split
                a = int(round(impr * 0.6))
                parts = [(a, round(pos - 0.3, 1)), (impr - a, round(pos + 0.5, 1))]
            for n, p in parts:
                clicks = max(0, int(round(n * ctr(p) * (0.85 + 0.3 * rng.random()))))
                if q.startswith("tealark") and p < 2:
                    clicks = int(round(n * 0.45))
                rows.append((q, BASE + path, clicks, n, p))
    # URL variants that must merge onto the same pages
    rows.append(("matcha powder", "http://example.com/matcha?utm_source=x", 18, 400, 6.5))
    rows.append(("sencha tea", "HTTPS://WWW.EXAMPLE.COM/blog/sencha-guide", 14, 300, 6.0))
    rows.append(("green tea", "https://www.example.com/green-tea/#reviews", 40, 1500, 14.5))
    out = Path(dest) if dest else HERE
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "gsc.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["query", "page", "clicks", "impressions", "position"])
        w.writerows(rows)
    return len(rows)


if __name__ == "__main__":
    import sys
    dest = sys.argv[1] if len(sys.argv) > 1 else None  # optional output folder, default: next to this file
    write_site(dest)
    n = write_gsc(dest)
    print("wrote %d pages and %d Search Console rows to %s" % (len(PAGES), n, dest or HERE))
