# 0001: How remarks on wine are read (a spike)
- Status: Proposed
- Date: 2027-01-02

Proposed, not accepted: the rule set beforehand has an answer, but the one check by a person did not clear the key it
is measured against.

## Context
The registry reads what is said of a wine (a remark, or a critic's sentence) with word lists. The question: can an
established, repeatable method say which qualities a sentence speaks of, how much ("a lot" or "a little"), how it is
felt and how strongly, better than those lists? This is aspect-based sentiment analysis. A second question, whether it
orders wines better, was not run.

## Options compared

| | Method | Licence |
|---|---|---|
| C0 | Majority answer (a floor) | none |
| C1 | Today's word lists, frozen before the work | this repository, MIT |
| C2 | VADER 3.3.2 with a spaCy 3.8.11 dependency parse; qualities from C1's words | MIT, MIT |
| C3 | Word and character n-grams, logistic regression, scikit-learn 1.10.0 | BSD-3-Clause |
| C4 | bge-small-en-v1.5 sentence embeddings, logistic regression | MIT |
| C5 | LangChain (core 1.9.8, community 0.4.2, which is being sunset) with Qwen2.5-1.5B-Instruct Q4_K_M in llama.cpp | MIT, Apache-2.0 |
| C5L | The same with Qwen3.5-4B Q4_K_M | MIT, Apache-2.0 |
| C6 | deberta-v3-base-absa-v1.1, feeling only; a yardstick | MIT on its card; trained on SemEval data with no stated licence |

## How it was measured

- A protocol and the decision rule were written before any sentence was labelled or any method scored.
- Critic text: Wine Reviews (Wine Enthusiast, collected; CC BY-NC-SA 4.0 as the collector states it), private use.
  Remarks: invented to a design, because no public source with a stated licence was found.
- Labels: two AI readers of one family, blind to each other and to the methods; a third decided where they differed. On
  the held-out sentences their agreement (Cohen's kappa) was: which qualities 0.96 (critics) and 0.97 (remarks), amount
  0.94 and 0.99, feeling 0.86 and 0.93. That shows they read the guideline alike, not that they are right.
- Held out: 400 critic sentences from producers unseen in training, and 186 remarks. Sealed with a checksum, and opened
  once after every method and setting was frozen.
- P1: macro F1 of (quality, amount) on the critic sentences. P2: the same on the remarks. P3: macro F1 of feeling on
  the remarks, quality given. Intervals are 95% bootstrap; differences use paired approximate randomisation with Holm's
  correction over 16 tests.
- The rule: a method replaces C1 only if P1 is higher by 0.05 or more (corrected p under 0.05), P2 is not lower by more
  than 0.03, output is identical over 5 runs, and it is fast enough (a remark within 10 s; all reviews within 24 h).
  For feeling: P3 at least 0.05 above C0, with the same conditions on p, repeats and speed. Among those, the best; the
  simpler one if they cannot be told apart.

## Results

| | P1 critics | P2 remarks | P3 feeling, remarks | Seconds a sentence | Identical over 5 runs |
|---|---|---|---|---|---|
| C0 | 0.08 (0.07-0.08) | 0.01 (0.01-0.02) | 0.07 (0.05-0.09) | under 0.001 | 100 of 100 |
| C1 | 0.69 (0.65-0.72) | 0.55 (0.46-0.62) | 0.07 (0.05-0.09) | under 0.001 | 100 of 100 |
| C2 | 0.68 (0.65-0.72) | 0.52 (0.43-0.59) | 0.30 (0.24-0.35) | 0.003 | 100 of 100 |
| C3 | 0.73 (0.69-0.76) | 0.42 (0.34-0.49) | 0.24 (0.19-0.28) | under 0.001 | 100 of 100 |
| C4 | 0.66 (0.62-0.70) | 0.47 (0.39-0.54) | 0.45 (0.40-0.52) | 0.009 | 100 of 100 |
| C5 | 0.29 (0.24-0.32) | 0.40 (0.31-0.47) | 0.35 (0.28-0.42) | 3.2 | 100 of 100 |
| C5L | 0.52 (0.47-0.56) | 0.70 (0.62-0.76) | 0.64 (0.57-0.71) | 11.2 | 40 of 40 |
| C6 | - | - | 0.37 (0.32-0.42) | not timed | 100 of 100 |

Against C1, corrected: no method is shown better on P1 (C3 is +0.04, p 0.31; C5 and C5L are worse). On P2, C5L is
better (+0.15, p 0.018) and C5 worse. Every method beats C0 on P3 (p 0.002). C4 beats C2 and C3 on P3 (not corrected;
this comparison was added after the scores were seen).

## The check by a person

One person labelled 50 held-out sentences, 25 of each kind, without seeing the other labels. The rule written
beforehand: where kappa between person and key is under 0.6, the key cannot be trusted for that part. 13 were answered
"can't tell" (10 remarks, 3 critic), which the rule did not foresee; the first column counts them as "nothing found".

| Kappa, person against key (95%) | As written | Without "can't tell" (added after) |
|---|---|---|
| Critics, which qualities | 0.55 (0.40-0.69) | 0.55 (0.40-0.69) |
| Critics, amount | 0.42 (0.13-0.69) | the same |
| Critics, feeling | 0.01 (-0.23-0.35) | the same |
| Remarks, which qualities | 0.57 (0.37-0.75) | 0.76 (0.55-0.93) |
| Remarks, amount | 0.75 (0.40-1.00) | the same |
| Remarks, feeling | 0.56 (0.24-0.88) | the same |

- As written, only amount on remarks clears 0.6. Without the word "whole", whose amount is fixed by rule, amount is
  0.28 (critics) and 0.62 (remarks).
- A flaw of ours: the labelling page had the neutral feeling and the unstated amount already chosen. The low feeling
  and amount figures are partly the page's fault and cannot be separated from real disagreement.
- Where person and key both gave a like or a dislike, they agreed 9 times of 9 and were never opposite (added after).
- Scored against the person's remarks instead of the key, C1 to C5L all lie between 0.26 and 0.31 on (quality, amount):
  C5L's lead on P2 does not show there. 25 sentences, no test.

## Decision
By the rule:

- **Qualities and amount: keep the word lists (C1).** No method passes. This rests on P1, which on critic sentences
  only says how well a method copies the AI readers, not whether it is right.
- **Feeling: C4 passes and is the best that does.** C5L scores higher but misses the 10 s limit; C6 cannot be adopted
  as it stands. This is agreement with the AI readers only: the person's check did not clear the key for feeling. The
  word lists do not read feeling at all (C1 equals C0).

Nothing in the product changes on this record.

## Consequences

No new dependency and no code change. Work on feeling would start from C4 as a trial. The held-out set is spent.

## What is not known

- Whether the key is right, above all for critic sentences and for feeling.
- How real remarks go: the scored ones are invented. Critics rarely dislike. One publisher, English, up to 2017.
- Whether any method orders wines better (not run).
- C5L's time on an idle machine: 11.2 s was measured with its own four threads busy, close to the limit. Its feeling on
  critic sentences was not run, and its repeat run used 40 sentences, not 100.

## What would change the decision

A key that people stand behind (kappa 0.6 or over, nothing chosen beforehand on the page); real remarks labelled by
their author; or C5L within 10 s where it would run, with a P1 that meets the rule.

## References
- Pontiki et al., SemEval-2014 Task 4: https://aclanthology.org/S14-2004.pdf
- Dror et al., testing significance in NLP: https://aclanthology.org/P18-1128/
- Hendrickx et al., aspects of wine reviews: https://aclanthology.org/P16-2050.pdf
- Hutto and Gilbert, VADER: https://github.com/cjhutto/vaderSentiment
- A hand-labelled beer set, as precedent for method: https://huggingface.co/datasets/deniseiras/ABSA_beer
