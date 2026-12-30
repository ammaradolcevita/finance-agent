"""The month map: a picture of one month of the everyday account. A MODULE, like a lamp in a house.

It READS the records and calculates everything from them. It has no table, and nothing in the app depends on it. It saves
only the user's answer when a month is over (closing.py): an ordinary transfer and a line in the change log.
Files: rules.py (the maths), service.py (reads the records), closing.py, models.py, tools.py (the two tools),
ui/draw.js (ONLY the picture: change the look here), ui/map.js (what a tap does), ui/map.css (colours).

To remove it: delete this folder and tests/test_*month_map*.py, then the lines that tests/test_month_map_isolated.py lists.
"""
