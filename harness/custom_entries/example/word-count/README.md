# Word count

Counts the words of every text and Markdown file in a project, and lists the most used ones.

## How to use it

Ask Haskap for a word count of your project, or add the step "Word count" to a plan. To leave
short words out, say so in the step's task with a line like `shortest: 4`.

## What it makes

- `report.md`: a table of the files and their words, and the most used words
- `words.json`: the same numbers, for another step

## What it can access

It reads the project's files and changes none of them. It uses no model and no network.
