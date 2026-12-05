"""Maps: shows a Google map in the chat, for a place or a route.

The map is a Maps Embed iframe drawn by the browser; the model only picks what
to show. Google finds the place or route from plain words, so there is no
geocoding here, and Embed maps cost nothing.
"""

from app.tools.base import Shown, Tool

MODES = ("driving", "walking", "bicycling", "transit")


async def show_map(user: dict, place: str = "", origin: str = "", destination: str = "",
                   travel: str = "driving") -> Shown:
    if origin and destination:
        card = {"kind": "map", "origin": origin[:200], "destination": destination[:200],
                "travel": travel if travel in MODES else "driving"}
        return Shown(f"A map of the {card['travel']} route is now shown to the user.", card)
    if place := place or destination or origin:
        return Shown(f"A map of {place[:200]} is now shown to the user.", {"kind": "map", "place": place[:200]})
    raise ValueError("Give a place, or both an origin and a destination.")


TOOLS = [
    Tool(
        name="show_map",
        description=(
            "Show the user a Google map: of a place or search (place), or of a route "
            "(origin and destination). Use it when a map helps, e.g. 'where is', 'directions to'. "
            "The map doesn't tell you distances or times."
        ),
        parameters={
            "type": "object",
            "properties": {
                "place": {"type": "string", "description": "e.g. 'Willis Tower, Chicago' or 'coffee near Logan Square'"},
                "origin": {"type": "string", "description": "Where a route starts"},
                "destination": {"type": "string", "description": "Where a route ends"},
                "travel": {"type": "string", "enum": list(MODES)},
            },
        },
        run=show_map,
        label=lambda args: (
            f"Showing the way to {args['destination']}" if args.get("origin") and args.get("destination")
            else f"Showing {args.get('place') or args.get('destination') or 'a map'} on a map"
        ),
    ),
]
