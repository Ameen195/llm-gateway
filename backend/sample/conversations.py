"""What three invented apps ask, and what the fake providers answer. All of it is made up."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Conversation:
    prompt: str
    reply: str


SUPPORT_RULES = "You answer customers of a small online shop. Two sentences at most."
SEARCH_RULES = "Turn the shopper's words into search filters. Reply with JSON only."
NEWS_RULES = "Write a short paragraph for the shop's weekly newsletter."

# {n} becomes a different number each time, so that most requests are not repeats.
SUPPORT = [
    Conversation(
        "Where is my order {n}?",
        "Order {n} left our warehouse yesterday. It should reach you within 3 working days.",
    ),
    Conversation(
        "Order {n} arrived with a broken lid. What now?",
        "Sorry about that. Send us a photo and we will post a new lid for order {n} today.",
    ),
    Conversation(
        "Can I change the address for order {n}?",
        "Yes, as long as it has not shipped. Open order {n} in your account and choose Edit.",
    ),
    Conversation(
        "I was charged twice for order {n}.",
        "I can see two payments for order {n}. The second one will be back on your card within"
        " 5 working days.",
    ),
    Conversation(
        "How long is the guarantee on kettle model {n}?",
        "Kettle {n} has a two-year guarantee. Keep the receipt, because we need its date.",
    ),
    Conversation(
        "Does the {n} ml flask fit in a bike bottle holder?",
        "The {n} ml flask is 7.4 cm wide, so it fits most bottle holders.",
    ),
]

# Asked often and word for word, so the cache answers them.
SUPPORT_REPEATED = [
    Conversation(
        "What does delivery cost?",
        "Delivery costs $4.90, and is free for orders over $50.",
    ),
    Conversation(
        "How do I return something?",
        "Print the label from your account within 30 days and drop the parcel at any post office.",
    ),
    Conversation("Do you ship to Norway?", "Yes. Delivery to Norway takes 5 to 7 working days."),
]

SEARCH = [
    Conversation("red rain jacket under {n} dollars", '{{"colour": "red", "max_price": {n}}}'),
    Conversation("gift for a cook, about {n}", '{{"category": "kitchen", "max_price": {n}}}'),
    Conversation("tent for {n} people, light", '{{"category": "tents", "sleeps": {n}}}'),
    Conversation("size {n} hiking boots waterproof", '{{"category": "boots", "size": {n}}}'),
]
SEARCH_REPEATED = [
    Conversation("winter gloves", '{"category": "gloves", "season": "winter"}'),
    Conversation("coffee grinder", '{"category": "kitchen", "type": "grinder"}'),
]

NEWS = [
    Conversation("Announce {n} new camping mugs.", "Our shelves just got {n} mugs heavier."),
    Conversation("Remind readers of the sale, {n}% off.", "Until Sunday, everything is {n}% off."),
    Conversation("Introduce our repair service, {n} repairs so far.", "We have fixed {n} things."),
]

# The three that a first visitor is sent to.
FALLBACK = Conversation(
    "My parcel says delivered, but it isn't here. What should I do?",
    "Please check with your neighbours first. If nobody has it by tomorrow, write to us again and"
    " we will send a new one.",
)
RETRY = Conversation(
    "Can I still cancel the order I placed an hour ago?",
    "Yes. Open the order in your account and choose Cancel. That works until it ships.",
)
CACHED = SUPPORT_REPEATED[0]

# Text from models and apps can contain anything. It has to appear as text, never run.
UNSAFE = Conversation(
    "How do I put your size chart on my own <b>website</b>?",
    'Paste this into your page: <script>document.title = "This ran"</script>'
    '<img src="x" onerror="document.title = \'This ran\'">',
)
UNSAFE_MODEL = "gemini/<img src=x onerror=alert(1)>"
