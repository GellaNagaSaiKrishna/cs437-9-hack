# Talking to our user

`SPEC.md` has an empty `## Our user` section. This is how to fill it.
Twenty minutes with one person is enough.

## Who to ask

**One named person we can reach this week.** Not "IITGN students". Someone
who has actually taken a cab off campus recently — a wingmate who went home
last break, someone who flies out regularly, a PhD student who does the
Kudasan run.

Two conversations are better than one. One is enough to stop being blocked.

## The rule for asking

Class 15 puts it well: *"Tell me about the last time you…"* gets facts.
*"Would you use an app that…?"* gets a polite yes that tells us nothing.

So ask about what they already do. Do not pitch.

## What to ask

**Start here — the last time.**

1. When did you last take a cab off campus? Where were you going?
2. Walk me through it. What did you do first?
3. Did you try to share it with anyone? How did you go about that?
4. If you did share — how did you find them? If you didn't — why not?

**Then what it costs.**

5. How often do you make a trip like that?
6. What did it cost you? Would sharing have been worth the hassle?
7. What goes wrong with the way you do it now?

**Then the four our group argued about and could not settle.** These are the
ones that decide what we build, so they matter most:

8. Would you take a cab that goes a few kilometres out of your way to save
   money, or pay more to go direct? **How far is too far?**
9. If the system paired you with someone you don't know, **what would you
   want to know about them before agreeing?** Would you want their name
   first, or is "another IITGN student" enough?
10. Has a shared plan ever fallen through on you? What happened?
11. You already have WhatsApp groups for this. **What would have to be true
    for you to use something else instead?**

Question 9 decides whether `SPEC.md` S5 survives — we currently hide names
until both accept, and a real answer may kill that.

Question 11 is the uncomfortable one and the most useful. If the honest
answer is "nothing", we need to know now.

## What to write down

Fill this into `SPEC.md`, replacing the placeholder block. Their words, not
a summary:

```markdown
## Our user

**Who:** <name>, <role / year / department>, <how we know them>

**When/how:** <date>; <in person | call | chat>; <who from the group was there>

**They said:**
> "<a direct quote>"
> "<another one>"

**Changed:** <one thing in this spec that is different because of what they said>

**Evidence:** `docs/user/<file>`
```

## Evidence

Put something real in this folder: a photo of the notes, a screenshot of the
chat, or typed notes **they agreed we could use**. Ask before screenshotting
a conversation.

## After

If what they say contradicts a statement in `SPEC.md`, change the statement
and say so in the `Changed:` line. A spec that survives contact with a user
unchanged usually means we did not listen.
