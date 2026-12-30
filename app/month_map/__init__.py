"""The month map: a picture of one month of the everyday account. A MODULE, like a lamp in a house.

It only READS the records and calculates everything from them. It has no table and writes nothing, so nothing in the
app depends on it. Files: rules.py (the maths), service.py (reads the records), models.py, tools.py (the one tool),
ui/draw.js (ONLY the picture: change the look here), ui/map.js (what a tap does), ui/map.css (colours).

To remove it: delete this folder and tests/test_*month_map*.py, then the lines that tests/test_month_map_isolated.py lists.
"""
