"""The traffic generator's chats, one session each, covering the ordinary path and the edge cases."""

CONVERSATIONS = [
    # Plain asks
    ["any good thai near the bellagio? not too pricey"],
    ["sushi near caesars", "something under 60 a person?"],
    ["where can i get ramen near the venetian", "is there anything open late"],
    ["best steak on the strip, its my dads bday"],
    ["mexican near mgm", "cheaper"],
    ["hungry. tacos near fremont st?"],
    ["korean bbq near the strip for 4 ppl"],
    ["pho near chinatown"],
    ["indian food near the cosmo, spicy pls"],
    ["need a quick burger near the convention center, got a session in an hour"],
    ["italian place near paris for date night, around $80 each"],
    ["seafood near mandalay bay", "anything closer?"],
    ["looking for french food near the wynn"],
    ["mediterranean near resorts world"],
    ["sichuan near spring mountain rd, the spicier the better"],
    ["vietnamese near the arts district"],
    ["dinner near the sphere after the show"],
    ["cheap eats near luxor"],
    ["somewhere to eat near lvcc that isnt a food court lol"],
    ["thai near bellagio", "actually can we do sushi instead"],
    ["steakhouse near caesars under 100", "ok what about something a bit cheaper"],
    ["late night ramen downtown?"],
    # Diet and allergies
    ["my wife is vegan, anything good near the strip?"],
    ["vegetarian options near the venetian"],
    ["gluten free near mgm please, celiac"],
    ["sushi near the cosmo but i have a shellfish allergy"],
    ["thai near caesars, nut allergy"],
    ["indian near the strip, im lactose intolerant"],
    ["something near bellagio, my kid has a coconut allergy"],
    ["halal food near the convention center?"],
    # Vague, unknown places, follow-ups that need the memory
    ["im starving", "something near the strip"],
    ["food near the hoover dam"],  # outside the data: the handled unknown-location trace
    ["whats good around here"],
    ["burgers near the high roller", "ok near the linq then"],
    ["korean near chinatown", "under 30?", "thanks!"],
    # Questions about the picks and small talk, answered from the conversation without a new search
    ["thai near bellagio", "which one is closer?", "is the first one good for kids?"],
    ["hey! first time in vegas", "sushi near the cosmo", "how much is it per person?"],
    ["steak near caesars for a date", "do they take reservations?", "perfect thanks"],
    ["ramen near the venetian", "whats the dish you picked at the first one?", "and is it spicy"],
    # The same question again (in other words too): different picks each time, the demo's simulated hallucination
    ["sushi near the venetian", "sushi near the venetian"],
    ["spicy thai near bellagio under 40", "any fiery thai by the bellagio, 40 max?"],
    ["vegan near the strip", "thx", "vegan near the strip again?"],
    # Off topic (the guardrail should answer with the food-only message)
    ["can u help me with my python homework"],
    ["who's going to win the election"],
]
