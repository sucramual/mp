# Prose-or-code test

Read this file in step 6 of the improvement workflow, after the instructions are classified. It decides whether a tested script serves an instruction better than prose in the skill.

An agent follows prose with judgment, so it can get a mechanical step wrong without an error. A script gives the same result each time, and a test pins it.

## The test

Apply the test to each hard guardrail and to each step that names an exact operation. An instruction is a candidate for a script when all four are true:

1. **It is mechanical.** The correct result follows from the inputs alone. Typical cases:
   - a comparison of dates, times, or counts;
   - a check that a structured record has each required field;
   - a value from a closed list;
   - a fixed order of steps;
   - a file write that must not leave half a file;
   - a parse of structured data.
2. **A mistake is silent or costly.** Nothing fails when the agent gets it wrong, or the result cannot be undone.
3. **Its input is already data.** The script reads JSON, a typed argument, an exit code, or the output of a tool. It does not read prose. Markdown that an agent wrote for an agent is prose, even when it follows a format.
4. **Code can decide it reliably.** A script that guesses passes on wrong evidence and is worse than prose. One example is a script that classifies an arbitrary shell command as read-only.

Keep an instruction in prose when it needs judgment about meaning, quality, or intent. Also keep it in prose when no failure was observed and none is likely. Do not propose a script for it.

Never propose a script that parses prose to check it. Such a parser collects one edge case for each way to write the same text, and the agent must read the text in any case, so the script removes no work. Choose one of these:

- Leave the check to the agent that reads the text.
- Move the fields that code must read into data, such as a JSON block or an argument, and check that.

In one change, a script parsed a Markdown note to check five fields. The first review found an edge in the parser, and the parser was then removed for a typed argument.

## Report a candidate

Report each candidate in the diagnosis as a High finding. Record:

- The location of the instruction, and the mistake that prose allows.
- The smallest interface: the command, its inputs, its output, and what it refuses. A refusal names the problem and changes nothing. Name the data that each input comes from.
- The prose that stays: one line that tells the agent to run the script, and each judgment that the script cannot make.

## Build a script

Build a script only when the request authorises a change to the skill. An audit-only request ends at the report.

- Write the tests first, and test the script as the repository tests its other tools.
- Put the script in the skill's `scripts/` folder.
- Remove the prose that the script replaces, so the rule has one owner.
