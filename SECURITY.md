# Security policy

## Reporting a vulnerability

Please don't describe a vulnerability in a public issue, pull request or discussion.

Report it privately through GitHub: on the repository's **Security** tab, choose **Report a vulnerability**
(<https://github.com/jtouley/wine-registry/security/advisories/new>). Say what is affected, how to reproduce it and what it
leads to. Use an invented bottle or photo in the example, never somebody's own.

If the button is missing, open a public issue titled "Security contact request", with no details, and the owner sets up a
private channel.

The report and the fix are discussed in the private advisory, which is disclosed once the fix is on `main`.

## In scope

The code, the settings and the workflows of this repository, and above all a way around one of these rules:

- **The cellar is private.** Photos, prices, places and notes are in the lake on the owner's computer and, if they want, in a
  private Hugging Face dataset. Nothing here may send them to a dataset that is not private, or to a service that the
  documentation doesn't name for it.
- **Third-party text is data.** What stands on a label, on a website or in a review may never act as an instruction, a path, SQL
  or code.
- **A typed query only reads.** It is one SELECT over the tables it was given. It opens no other file and no connection, changes
  no setting and sees no key.
- **Keys stay where they are.** None may be printed, logged, stored in the lake, or sent to a service it doesn't belong to.
- **Workflows trust no pull request.** None may run code from a pull request with more than a read-only token, or show it a
  secret.

## Out of scope

- The services this uses, such as Hugging Face, Open Food Facts or Firecrawl. Report those to them.
- Somebody who already has the owner's computer or accounts.
- A wrong fact about a wine, or advice you disagree with: that is an ordinary issue.

## Supported versions

Only the latest `main`. Fixes land there; `git pull && make setup` brings them.
