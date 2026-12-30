"""app_guide: the handbook Claude opens when the short rules (app/instructions.py) are not enough.

- TOPICS: plain text per topic.
- RECIPES: worked examples of recording. tests/test_guide.py really previews and saves every one of them and checks
  the balance, the spending, the income and what the app's card shows, so the handbook can't promise something the server
  can't do. The table in the topic what_counts is made from them.

Public file: all names and amounts are made up.
"""

import json
from dataclasses import dataclass, field

from app.services.query import SCHEMA_CARD


@dataclass(frozen=True)
class Recipe:
    topic: str
    situation: str
    transactions: list[dict]
    card: str = "0"            # what changes on "Card" (the everyday euro account)
    spending: str = "0"        # what it adds to spending, in euros
    income: str = "0"          # what it adds to income, in euros
    received: str = "0"        # what it adds to "received" on the card of the everyday account in the app
    borrowed: str = "0"        # and to "borrowed" ("spent" there = spending)
    needs: list[dict] = field(default_factory=list)      # records that must exist first (for the test only)


LENT = {"type": "expense", "amount": "30", "category": "Loans", "merchant": "Sam", "account": "Card"}
BORROWED = {"type": "transfer", "amount": "60", "account": "Desk", "to_account": "Card", "category": "Loans"}

RECIPES = [
    Recipe("recording", "Coffee and a cake for 6.40, no separate prices known",
           [{"type": "expense", "amount": "6.40", "category": "Cafe", "account": "Card",
             "items": [{"name_raw": "coffee"}, {"name_raw": "cake"}]}], card="-6.40", spending="6.40"),
    Recipe("recording", "Receipt: juice 3.00 and rice 2.50, the rice was 0.50 off",
           [{"type": "expense", "amount": "5.50", "category": "Cafe", "account": "Card", "source": "receipt",
             "items": [{"name_raw": "juice", "price_eur": "3.00"},
                       {"name_raw": "rice", "price_eur": "2.50", "discount_eur": "0.50"}]}],
           card="-5.50", spending="5.50"),
    Recipe("recording", "The shop gave 5 back for something returned",
           [{"type": "refund", "amount": "5", "category": "Cafe", "account": "Card"}], card="5", spending="-5"),
    Recipe("recording", "Paid the rent of 90",
           [{"type": "expense", "amount": "90", "category": "Rent", "account": "Card"}], card="-90", spending="90"),
    Recipe("recording", "The salary of 300 came in",
           [{"type": "income", "amount": "300", "category": "Salary", "account": "Card"}], card="300", income="300", received="300"),
    Recipe("transfers_and_loans", "Moved 20 to savings",
           [{"type": "transfer", "amount": "20", "account": "Card", "to_account": "Savings"}], card="-20"),
    Recipe("transfers_and_loans", "Took 25 back from savings",
           [{"type": "transfer", "amount": "25", "account": "Savings", "to_account": "Card"}], card="25"),
    Recipe("transfers_and_loans", "Lent Sam 30", [LENT], card="-30"),
    Recipe("transfers_and_loans", "Sam gave the 30 back",
           [{"type": "income", "amount": "30", "category": "Loans", "merchant": "Sam", "account": "Card"}], card="30", received="30",
           needs=[LENT]),
    Recipe("transfers_and_loans", "Sam owed 30 and now gives 70",
           [{"type": "income", "amount": "70", "category": "Loans", "merchant": "Sam", "account": "Card"}], card="70", received="30",
           borrowed="40", needs=[LENT]),
    Recipe("transfers_and_loans", "Borrowed 50 from Kim",
           [{"type": "income", "amount": "50", "category": "Loans", "merchant": "Kim", "account": "Card"}], card="50", borrowed="50"),
    Recipe("transfers_and_loans", "Paid Kim the 50 back",
           [{"type": "expense", "amount": "50", "category": "Loans", "merchant": "Kim", "account": "Card"}], card="-50"),
    Recipe("transfers_and_loans", "I paid the whole dinner of 60, my share is 20, Sam owes me 40",
           [{"type": "expense", "amount": "20", "category": "Cafe", "account": "Card"},
            {"type": "expense", "amount": "40", "category": "Loans", "merchant": "Sam", "account": "Card"}],
           card="-60", spending="20"),
    Recipe("transfers_and_loans", "Sam paid the dinner, my share is 20 and I pay it back now",
           [{"type": "expense", "amount": "20", "category": "Cafe", "account": "Card",
             "context": "dinner with Sam, my share"}], card="-20", spending="20"),
    Recipe("work_and_value", "Took 45 of profit from the work account to the card",
           [{"type": "transfer", "amount": "45", "account": "Desk", "to_account": "Card"}], card="45", received="45"),
    Recipe("work_and_value", "Put 80 into the work account last week, now takes the same 80 back",
           [{"type": "transfer", "amount": "80", "account": "Desk", "to_account": "Card", "tags": ["own-money"]}], card="80"),
    Recipe("work_and_value", "Needed money, borrowed 60 from the work account for the card", [BORROWED], card="60", borrowed="60"),
    Recipe("work_and_value", "Put the borrowed 60 back into the work account",
           [{"type": "transfer", "amount": "60", "account": "Card", "to_account": "Desk", "category": "Loans"}], card="-60", needs=[BORROWED]),
    Recipe("dollars_and_coins", "Paid 10 dollars with the euro card; the bank took 9.40 euros",
           [{"type": "expense", "amount": "10", "currency": "USD", "amount_eur": "9.40", "category": "Cafe",
             "account": "Card"}], card="-9.40", spending="9.40"),
    Recipe("dollars_and_coins", "Paid 8 pounds; the bank took 9.60 euros",
           [{"type": "expense", "amount_eur": "9.60", "units": "8", "unit": "GBP", "category": "Cafe",
             "account": "Card"}], card="-9.60", spending="9.60"),
    Recipe("dollars_and_coins", "Moved 100 dollars from the dollar account; 91.50 euros arrived",
           [{"type": "transfer", "amount": "100", "currency": "USD", "amount_eur": "91.50", "to_amount": "91.50",
             "account": "Dollars", "to_account": "Card"}], card="91.50"),
    Recipe("dollars_and_coins", "Bought 2 coins; 40 euros left the card",
           [{"type": "transfer", "amount_eur": "40", "units": "2", "account": "Card", "to_account": "Coins"}], card="-40"),
]


TOPICS: dict[str, str] = {
    "recording": """\
RECORDING A PURCHASE
- category = what it was for. shop, place or person = merchant. Read the category descriptions in get_context: they say
  what belongs where. Look at how the same thing was filed before (find_transactions with text) when unsure.
- items = WHAT was bought, one line per product. A price only if it is on the receipt or the user said it; never guess,
  round or split a total. One product = the whole purchase (the server fills it in). Several products without prices:
  ask once, then save without prices. "2 x 1.50" = quantity 2, price_eur 3.00 (the line total).
- Subscriptions and regular bills: always the same name as last time, so they can be compared.
- discount_eur = money saved, positive; price_eur is already after it.
- context = the user's own extra story about THIS purchase, only if they told one. Never invent it, never call a purchase
  without context unplanned. A story about a day, a trip or a week is a note (topic plans_goals_notes).
- No date said = today. Say the date in words in the preview.
- Money back for a purchase = refund in the same category. Discounts are not refunds.
- Salary and other money that is really the user's = income.""",
    "transfers_and_loans": """\
OWN ACCOUNTS, LOANS, SHARED BILLS
- Between the user's own accounts = transfer. Never spending or income.
- Loans use the category whose kind is "excluded"; the person goes in merchant. Four directions: lent = expense,
  got it back = income, borrowed = income, paid it back = expense. None of them counts as spending or income.
- Who owes what: find_transactions with that category (and the person as text), then add up by direction. The spending and
  income views leave loans out.
- Use one spelling per person: the app tells a debt coming back from new borrowed money by the name (topic what_counts).
- Shared bill, the user paid everything: two records in one preview, their own share in the real category and the rest as
  a loan to the others. Recording only the share would leave the balance higher than the bank shows.
- Shared bill, someone else paid: nothing left the account yet. Record the share when the user pays it back.""",
    "dollars_and_coins": """\
OTHER CURRENCIES AND COINS
- Give `amount` + `currency` (EUR or USD) as the user said it. If the bank shows what it really took in euros, add
  `amount_eur`: that real amount is then used. Without it the server converts at that day's ECB rate: say it is an estimate.
- Any other currency: `amount_eur` (what the bank took) + `units` + `unit` (the foreign amount and its code).
- Transfer between a dollar and a euro account: `to_amount` = what really arrived. Changing its amount later recalculates
  what arrived at the ECB rate: to keep the real amounts, void it and record it again.
- Coins: buying or selling = transfer between a money account and the coin account, with `units` = the number of coins.
  Coins received as a gift or reward can't be recorded: say so.
- Today's value and gain of a coin: account_balance (value_eur) or the app (open_app). In get_context a coin account's
  put_in is the money put in, NOT what it is worth.
- Total of everything: add euro balances, dollar accounts in euros (account_balance gives balance_eur) and coins at
  value_eur. If a price or rate is missing, say what is left out.""",
    "work_and_value": """\
WORK ACCOUNT AND ACCOUNT VALUES
- Work account (kind work): a profit = income, a loss = expense, each in its own category, in the account's currency. No
  category for losses yet: propose one first.
- "My account is worth X now" for a savings or investment account without coins = revaluation with new_value_eur, given in
  the ACCOUNT'S OWN currency (dollars for a dollar account). Use one way per account, not both, or the profit counts twice.
- Money moved from the work account to any other own account (everyday, savings, coins) is one transfer. The app shows it as
  received, "Profit from ...": the user took the profit home. Two exceptions: a loan (loans category), and the user's OWN
  money coming back, which they had put into the work account earlier: tag own-money.
- Which one is it? Only the user knows. "Withdrew", "took my profit", nothing said = profit, no question needed. "Took my
  money back", "returned my deposit" = own-money. "Borrowed from my work account", "I will put it back" = a loan from
  themselves: the loans category; putting it back = a transfer the other way with the same category. Still owed = out minus
  back (find_transactions with that category). Partly both = two transfers. If they put money in a short time ago and now
  the same amount comes back, ask one short question. The preview says how it counts: show that line.
- Marked wrong? update_transaction: the whole tags list (it replaces the old one) with or without own-money; category = the
  loans category, or "" to take it off a transfer.
- Money put INTO the work account is a plain transfer: neither spending nor a loss.
- The tag shows in find_transactions, not in the run_query views.
- What the app and the chat tools count, and why they can differ: topic what_counts.""",
    "what_counts": """\
WHAT SHOWS UP WHERE (when the user asks "why does it say...", "is this in spent?", "where did this money come from?")
The app's card of an account shows, for the chosen period:
- spent = purchases minus refunds. The rent is in it, in full.
- received = income + profit taken home from the work account + lent money that came back.
- borrowed = money that has to go back, from a person or from the user's own work account. Shown only when there was any.
  It is what was borrowed IN that period, not what is owed now: borrowed and paid back in the same month still shows. Owed
  now: find_transactions with the loans category, add up per person.
- In none of them: moving own money (to or from savings, own money back from work), lending, paying a loan back. These change
  the balance and are in the list.
The kind of the category decides:
- regular = everyday spending: in spent, and it takes money from its day on the month map.
- structural = a fixed cost, the rent: in spent, but not one day's spending on the map. Example: 1500 on the 1st, 30 days
  ahead = 50 a day; the rent of 900 leaves 600 = 20 a day. As everyday spending it would be one huge hole instead.
- excluded = loans: neither spent nor income.
Debt coming back or a new loan? The app follows every person by the name on the record. Money from somebody who owes the user
is their debt coming back (received); more than that, or from somebody who owes nothing, is borrowed. It only works if the loan
was recorded, with the same name. "Borrowed" shown for money a friend returned = the lending was never recorded, or the
name differs: offer to add or fix that record.
On the month map (the everyday account): money that comes in or goes out without being everyday spending (income, rent,
transfers, loans) is shared over the days left and marked on its day; tapping the day names the source.
Where the numbers differ, and both are right:
- Insights in the app and v_income count only earned money: no loans, also not lent money that came back.
- accounts_overview, analysis_context and v_spending include the work account: its profit counts when it is made, so taking it
  home adds nothing. The app's "All accounts" leaves the work account out and counts what came home. For ONE account these
  tools show profit taken home as money moved, the app calls it received. Show work records apart and say so.
- A period with records from before the account's opening balance: they are in spent and received, but the balance started
  later, so start + in - out is not the balance there.""",
    "fixing": """\
FIXING THINGS
- Find it first: find_transactions. Show old and new, get a yes, then update_transaction (amount in the account's own
  currency, category, account, date, merchant, context, tags).
- A product or its price in a saved record can't be edited: offer to void the record and record it again with the right
  products. Show both steps, one yes.
- Cancel = void_transaction with a short reason; undo=true brings it back. You can't erase a record.
- A record the user deletes with the app's own button goes to Recently deleted (app: Accounts). It can be restored for
  7 days, then it is erased for good. To get rid of a record completely, the user deletes it there.
- The bank shows less than the app: look for a forgotten purchase first. If nothing is found, offer to record the difference
  as unrecorded money. The bank shows more: ask what came in.
- Categories: update_category (rename, move, describe, archive), merge_categories (moves all records; there is no undo
  button), add_category. Propose, explain the effect in one line, wait for a yes. Two levels at most. Every category needs
  a description that says what belongs there and what does not.
- "From now on X goes under Y": there is no separate memory for rules yet. Offer to write it into Y's description.""",
    "analysis": """\
QUESTIONS AND REVIEWS
- Totals and "where did it go": accounts_overview. Why, patterns, review, advice: analysis_context (every record with its
  own text, plus the account notes: list_notes is not needed on top).
- Records dated before an account's opening balance are history: real spending and income, usable like any other, but no
  balance existed yet. They are included in the totals; `history` only shows which part they are.
- "How often do I buy X": run_query on v_items. The same product is written in several ways, languages and brands: first
  list the different names, pick the ones that fit and SAY which ones you counted and which you were unsure about.
  Use prices only where price_known. The shop is the category for shops that have their own, otherwise the merchant.
- A pattern needs at least 3 purchases, otherwise call it a one-off. Name the source of any context you use.
- Say how much data is behind an answer. Facts first, then "my estimate".
- Be neutral and kind: count good days; never "failed" or "overspent"; never hide the number.
- Monthly review: 1. totals and biggest changes against last month, 2. what stands out, 3. bills and goals, 4. one to three
  concrete ideas, 5. offer to tidy unclear records.""",
    "money_left": """\
CAN I AFFORD IT, WILL IT LAST
1. forecast_month: balance, the average of everyday spending (imported history included), days left. It does NOT subtract
   planned payments.
2. list_planned_payments: subtract what is still due this month.
3. Add what the user tells you (food at home, a trip) and label it as your estimate.
"How much today", "how is my month going", "what is my buffer": month_map. What it calls buffer is not spent yet, not saved:
it covers bigger days. When a month is over, the app asks how much of what is left goes to savings (0 is fine); in the
chat: month_map shows it in `closing`, close_month saves the user's answer. If that transfer is deleted, the question comes back.
Answer with yes or no first, then the two or three numbers behind it.""",
    "plans_goals_notes": """\
PLANS, GOALS, NOTES (each only after showing it and getting a yes)
- Regular or future payment: save_planned_payment. It needs a category. On its day it is recorded as an ordinary expense by
  itself (tag "planned"): never record it again. Paid earlier than planned: record it, then mark_planned_payment_paid once
  with the new transaction id. Not bought after all: void the record. Known subscriptions = the planned list plus what the
  history shows (run_query); name both.
- Goals per account and month: save_goal, list_goals, mark_goal_day, repeat_goals (copies last month's).
- Notes belong to an account: save_note, with dates for a trip or an unusual week, without dates for thoughts. A dated note
  explains only purchases inside its dates on that account.
- No reminders: the app never contacts the user. A plan is only seen when someone looks.""",
    "database": """\
WHAT IS IN THE DATABASE (run_query reads these views)
Traps: joining v_spending with v_items repeats each total once per product, so never sum v_spending.amount_eur in such a join.
Refunds in v_items have positive prices. v_movements needs the opening date for a balance (use account_balance instead).
v_items.price_eur of a dollar account is in dollars. v_goals and v_planned_payments also hold removed and finished
rows: filter status = 'active'.

""" + SCHEMA_CARD,
    "about": """\
HOW THE APP IS BUILT
- The user talks to Claude (chat) or taps in the app screen. Both use the same tools on one server; the server alone talks to
  a PostgreSQL database. All totals are calculated by the server's code, not by Claude.
- Saving goes preview -> draft -> yes -> save, so what was shown is exactly what is stored. Every change is kept in change_log.
- What lies where: money events = transactions; products = items; what it was for = categories; stories = context (one
  purchase) or notes (an account); future payments = plans; monthly aims = goals.
FREELY: read, calculate, compare, estimate (labelled), prepare previews, open the app (open_app), propose improvements.
ONLY AFTER A YES: save_draft, update_transaction, void_transaction, add_category, update_category, merge_categories,
add_account, update_account, save_planned_payment, mark_planned_payment_paid, save_goal, mark_goal_day, repeat_goals,
save_note, close_month.
IMPOSSIBLE: move real money, see the bank, delete for good, send reminders, see what the user does in the app screen, edit a
product of a saved record, remember a rule by itself.
GOOD IMPROVEMENTS TO OFFER (one per chat): a missing category description, records left in a catch-all category, a repeating
payment that is not planned, a forgotten context when a purchase is unusually large.""",
}


def _recipe_text(r: Recipe) -> str:
    return f"- {r.situation}\n  preview_transactions(transactions={json.dumps(r.transactions, ensure_ascii=False)})"


def _what_counts() -> str:
    """One line per worked example: what it does to the everyday account's card. Tested like the examples themselves."""
    return "\n".join(f"- {r.situation}: balance {r.card}, spent {r.spending}, received {r.received}, borrowed {r.borrowed}"
                     for r in RECIPES)


def guide(topic: str) -> str:
    """The text of one topic, with its worked examples (made-up names: use the user's own accounts and categories)."""
    examples = [_recipe_text(r) for r in RECIPES if r.topic == topic]
    text = TOPICS[topic]
    if topic == "what_counts":
        text += "\n\nEVERY CASE, on the card of the everyday account (made-up names and amounts)\n" + _what_counts()
    if examples:
        text += "\n\nEXAMPLES (made-up names; use the user's own accounts and categories)\n" + "\n".join(examples)
    return text
