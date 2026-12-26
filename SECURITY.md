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
- **A change is added, never written over, and can be taken back.** A tool that writes saves in one call and names what it
  saved. The server cannot tell a person's words from text on a label or a page that an assistant passes on; it limits how much
  one program saves in a short time, and `take_back` undoes it. The server that an assistant starts on the owner's computer
  answers that program alone and opens no port.
- **Online, only the owner gets in.** The online server knows one Hugging Face account, by its fixed id, which it compares at
  the sign-in and at every request. An app is let in by a click of the owner, on a page that shows the whole address its access
  goes to, and saves only if the owner lets it. No tool takes the path of a file there.
- **Nothing online tells a secret.** No key, access token or one-time code is in a log or in the answer of a tool. A token is
  shown to whoever it is for, once, and only its hash is written down.
- **Workflows trust no pull request.** None may run code from a pull request with more than a read-only token, or show it a
  secret.

## Out of scope

- The services this uses, such as Hugging Face, Open Food Facts or Firecrawl. Report those to them.
- Somebody who already has the owner's computer or accounts.
- Slowing the online server down with many requests. Its address is open, or no app could reach it. A single request that stops
  it, or anything that a stranger learns, changes or destroys, is in scope.
- A wrong fact about a wine, or advice you disagree with: that is an ordinary issue.

## Supported versions

Only the latest `main`. Fixes land there; `git pull && make setup` brings them.
