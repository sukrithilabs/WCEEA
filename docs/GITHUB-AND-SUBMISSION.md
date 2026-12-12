# Publish to a private GitHub repository

The assignment guide asks for a private GitHub repository with instructor access. Keep the original student kit and generated learner evidence outside the source repository.

## First push

1. Sign in to GitHub and [create a private repository](https://github.com/new). Suggested name: `iti122-whatsapp-course-assistant`. Leave the new repository empty, then copy its HTTPS URL.
2. Open PowerShell in the extracted source folder. Initialize your local repository if needed, set your Git author if prompted, and review the list of staged files.

```powershell
git init -b main
if (-not (git config --get user.name)) {
    git config user.name (Read-Host 'Git author name')
}
if (-not (git config --get user.email)) {
    git config user.email (Read-Host 'Git author email or GitHub noreply address')
}
git add .
git status --short
git commit -m "Add ITI122 enquiry assistant and test documentation"
```

3. Push using the private repository URL you copied. Sign in in the browser if Git Credential Manager prompts you.

```powershell
$remote = Read-Host 'HTTPS URL of your private GitHub repository'
git remote add origin $remote
git push -u origin main
```

4. Open the repository on GitHub and confirm that it shows **Private**, the README renders, and the documentation links work. Add the instructor’s GitHub account through **Settings → Collaborators** when you have the exact account.

GitHub references: [Create a repository](https://docs.github.com/en/repositories/creating-and-managing-repositories/creating-a-new-repository), [HTTPS authentication with Git Credential Manager](https://docs.github.com/en/get-started/git-basics/caching-your-github-credentials-in-git).

## Add to the final submission

- Use the guide’s report headings Q1.1–Q3.2, answer sheets A and B, and your own reasoning. Include the AI usage log and signed contribution statement.
- Include the private repository URL, commit history, and your team’s work plan or task board.
- Keep the assessment evidence, browser screenshots and walkthrough tied to the same build, scenario run and generated document numbers.
- Confirm the local runner format and attachment format with the lecturer, and prepare the 5–8 minute walkthrough and live session.

Reference: ITI122 Student Assignment Guide, section 7.
