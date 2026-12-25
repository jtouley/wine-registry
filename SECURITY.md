# Security policy

## Reporting a vulnerability

Please don't describe a vulnerability in a public issue, pull request or discussion.

Report it privately through GitHub: on the repository's **Security** tab, choose **Report a vulnerability**
(<https://github.com/jtouley/wine-registry/security/advisories/new>). Say what is affected, how to reproduce it and what it
leads to. Use an invented bottle or photo in the example, never somebody's own.

If the button is missing, open a public issue titled "Security contact request", with no details, and the owner sets up a
private channel.

You get a first answer within 14 days. The report and the fix are discussed in the private advisory, which is disclosed once
the fix is on `main`, with credit if you want it.

## In scope

The code, the settings and the workflows of this repository, and above all a way around one of these:

- **The cellar is private.** Photos, prices, places and notes are in the lake on the owner's computer and, if they want, in a
  private Hugging Face dataset. Nothing here may send them to a dataset that is not private, or to a service that the
  documentation doesn't name for it.
- **Sign-in is for one person.** On a computer, the server is reached only by the client that starts it. A server that is reached
  over the internet lets in its owner and nobody else, and an app only as far as the owner allowed it. (Neither is in the
  repository yet; this holds from the day it is.)
- **Third-party text is data.** What stands on a label, on a website or in a review is never an instruction, a path, SQL or code.
- **A typed query only reads.** One SELECT over the tables it was given: no other file, no network, no setting, no key.
- **Keys stay where they are.** None is printed, logged, stored in the lake, or sent to a service it doesn't belong to.
- **Workflows trust no pull request.** None runs text from a pull request as code with more than a read-only token, or shows it a
  secret.

## Out of scope

- The services this uses, such as Hugging Face, Open Food Facts, Firecrawl or the app you talk to. Report those to them.
- Somebody who already has the owner's computer or accounts.
- A wrong fact about a wine, or advice you disagree with: that is an ordinary issue.

## Supported versions

Only the latest `main`. Fixes land there; `git pull && make setup` brings them.
