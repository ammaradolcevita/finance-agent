# Changelog

What changed for the person who uses the app, newest first. The commits hold the technical detail; the reasons are in their
messages. All examples in this repository are made up.

## 30 December 2026: the month map

**New**
- **The month map** on the everyday account: each day is a tile with coins. Money ÷ days = one day; what a day doesn't spend
  stays there, a day that costs more is paid by the earliest days that kept something. Tap a day for its balance in the
  morning, where money came from and who paid for whom. A module of its own (`app/month_map/`) that can be removed.
- **Closing a month:** when it is over, one question waits for an answer: how much goes to savings? 0 is an answer.
- **Planned payments record themselves** on their day.
- **The card explains the balance:** spent, received and, when there was any, borrowed. Profit taken home from the work account
  counts as received; a friend paying back a debt too; a loan is borrowed.
- **A transfer from the work account can say what it is:** profit, my own money, or a loan.
- **The handbook has a topic `what_counts`:** every case with what it does to balance, spent, received and borrowed. The table is
  generated from examples that the tests really record.

**Changed**
- Home is shorter in the chat: the newest 10 records, then "Show more". Full screen shows everything.

**Fixed**
- A day with a refund bigger than its purchases was shown as spending.
- A transfer to savings could be dated before that savings account existed, so the money vanished from the total.
- A payout in dollars could show two different euro amounts on two screens.

## 27 December 2026: deleting for real
- Records deleted in the app go to "Recently deleted", can be restored for 7 days, then the database erases them. The server
  itself still has no right to delete.
- Drafts keep no copy of a record once it is saved.

## 22 December 2026: an assistant that knows the books
- Short rules in every chat and a handbook whose examples are tested (`app_guide`).
- Products and the story behind a purchase are kept apart; prices are never invented.
- New search, savings chart, category screen; the short add form.

## 19 to 21 December 2026: the app inside the chat
- The MCP App: accounts, records, goals, planned payments, calendar, notes, investments with live prices.
- Euro and dollar accounts with daily exchange rates.

## 21 and 22 November 2026: the first version
- A remote MCP server with a token check, a PostgreSQL ledger, preview → yes → save, read-only SQL questions and a forecast.
