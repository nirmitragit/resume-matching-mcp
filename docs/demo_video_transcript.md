# Demo video: what to do and what to say

Total time: about 5 to 6 minutes.

Each step has three parts:
- **DO:** what to click or type.
- **SAY:** what to say out loud.
- **SEE:** what should be on the screen.

Type each command, then press Enter.

---

## Before you start

1. Open PowerShell in the project folder.
2. Type `.venv\Scripts\activate` and press Enter.
3. Type `cls` and press Enter.

---

## Part 1: Introduction (about 25 seconds)

**DO:** Show `docs/state_machine.md`, or the top of `README.md`.

**SAY:**
"This is a resume matching agent, built with LangGraph. It screens 100 resumes for a job, picks the top 10, and gives each one a hire, borderline, or no-hire decision. Then it answers my follow-up questions."

---

## Part 2: How it works (about 45 seconds)

**DO:** Show the state diagram. Then open `matching_agent.py` and scroll to `AgentState`. Then open `agent_tools.py` and scroll to the tool names.

**SAY:**
"The agent works in steps. First it reads the requirements. Round 1 screens all 100 resumes down to 10. Round 2 analyzes those 10. Round 3 gives each one a decision. Then it waits for my question. If I change a requirement, it runs all three rounds again."

---

## Part 3: Main session (about 4 minutes)

Start the agent:

**DO:** Type `python chat.py` and press Enter.

**SAY:** "I start the agent."

Now run each step below in order.

### Step 3.1: Find candidates

**DO:** Type `Find me candidates with Python and 3+ years experience` and press Enter.

**SAY:**
"I'm asking for candidates with Python and at least three years of experience. Round 1 scores all 100 resumes and keeps the top 10. Round 2 lists the strengths and gaps for each one. Round 3 gives each one a decision. In this sample, all ten are hires."

**SEE:** A table of 10 candidates. At the bottom: `Final round: 10 hire, 0 borderline, 0 no-hire.`

### Step 3.2: Compare the top 3

**DO:** Type `Compare the top 3 matches side by side` and press Enter.

**SAY:**
"Now I ask the agent to compare the top three. It puts them side by side, with the skills each one matches."

**SEE:** A table of 3 candidates. At the bottom: `Best overall: John Doe.`

### Step 3.3: Ask why John ranks above Jane

**DO:** Type `Why did John rank higher than Jane?` and press Enter.

**SAY:**
"Now I ask why John ranks above Jane. Here they tie on the requirements, so the agent says so. It then lists the other differences: John has 6 years of experience and Jane has 4."

**SEE:** `John Doe and Jane Roe tie at 100 on the requirements...`

### Step 3.4: Change a requirement

**DO:** Type `Also need Docker` and press Enter.

**SAY:**
"Now I change the requirements. I add Docker as a must-have. The agent runs all three rounds again and shows what changed. For example, Sanjay Mehta moved up from 7 to 5 because he has Docker."

**SEE:** The line `Changed: added must-have Docker`, a new table, and a `Ranking changes:` list.

### Step 3.5: Ask why John ranks above Jane again

**DO:** Type `Why did John rank higher than Jane?` and press Enter.

**SAY:**
"I ask the same question again. This time the answer uses Docker: John has it, and Jane does not."

**SEE:** `John Doe ranks higher (100 vs 56.2) because John Doe has Docker...`

### Step 3.6: Interview questions

**DO:** Type `Interview questions for John` and press Enter.

**SAY:**
"Next, the agent writes interview questions from the skills and years on John's resume."

**SEE:** Three numbered questions.

### Step 3.7: End the session

**DO:** Type `done` and press Enter.

**SAY:** "That ends this session."

**SEE:** `Session ended.` The program closes.

---

## Part 4: Borderline candidates (about 1 minute)

Start a new session:

**DO:** Type `python chat.py --thread borderline` and press Enter.

**SAY:** "Now a harder search, with a mix of results."

### Step 4.1: Search for a harder mix

**DO:** Type `Find me candidates with React, Kafka and 5+ years experience` and press Enter.

**SAY:**
"This search needs React, Kafka and five years of experience. Most candidates land in the borderline group. Vikram Shah has one year, not five, so the agent marks him borderline and suggests confirming his experience. Hana Nair has the years but no React, so the agent suggests showing hands-on React work."

**SEE:** `Final round: 1 hire, 8 borderline, 1 no-hire.` Point at Vikram Shah in row 2 and Hana Nair in row 5.

### Step 4.2: Interview questions for a borderline candidate

**DO:** Type `Interview questions for Vikram Shah` and press Enter.

**SAY:** "The questions test the gaps in his resume."

**SEE:** Questions about Kafka, React, and years of experience.

### Step 4.3: Change a requirement

**DO:** Type `Also need Docker` and press Enter.

**SAY:**
"I add Docker again. Candidates who have it move up. The agent shows each score change, for example Lara Malhotra went from 56.2 to 70.8."

**SEE:** The `Ranking changes:` list.

### Step 4.4: End the session

**DO:** Type `done` and press Enter.

**SEE:** `Session ended.`

---

## Part 5: Tests (about 20 seconds)

**DO:** Type `python -m pytest -q` and press Enter.

**SAY:**
"The project has 10 multi-turn conversation tests and unit tests for the rules. All 20 pass."

**SEE:** `20 passed`

---

## Part 6: Close (about 20 seconds)

**DO:** Show the "Design decisions and limits" section of `README.md`.

**SAY:**
"The scoring is rule-based, so every decision traces back to a requirement. Search uses keyword matching rather than embeddings, and the resumes are synthetic. The agent is a LangGraph state machine with a human feedback loop, and it runs in the terminal. Thank you."

---

## Recording checklist

- Record Part 1 and Part 2 first, then the terminal parts.
- If you make a mistake, stop, type `done`, and start that part again.
- If the video runs long, cut Step 3.6 (interview questions for John).
- Export the final video as MP4.
