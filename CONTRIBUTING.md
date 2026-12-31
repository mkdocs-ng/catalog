<!-- markdownlint-disable MD024 -->
# Contribution Guidelines

Thanks for your interest in contributing to our project. This page will give you a quick overview of how things are organized and, most importantly, how to get involved. Everyone is welcome to contribute, and we value everybody's contribution.

## Table of contents

1. [Add a project](#add-a-project)
2. [Update a project](#update-a-project)
3. [Project properties](#project-properties)
4. [Improve the data and the website](#improve-the-data-and-the-website)
5. [Code of conduct](#code-of-conduct)

## Add a project

If you like to suggest or add a project, choose one of the following ways:

- Suggest a project by opening an issue: Please use the suggest project template from the [issue page](https://github.com/mkdocs-ng/catalog/issues/new/choose) and fill in the requested information.
- Add a project by modifying the [projects.yaml](https://github.com/mkdocs-ng/catalog/blob/main/projects.yaml) and submitting a pull request with your addition. This can also be done directly via the [Github UI](https://github.com/mkdocs-ng/catalog/edit/main/projects.yaml).

Before opening an issue or pull request, please ensure that you adhere to the following guidelines:

- Please make sure that the project was not already added or suggested to the catalog. You can ensure this by searching the [website](https://catalog.mkdocs-ng.org/all/), the projects.yaml, and the issue list.
- Add the project to the `projects.yaml` and never to the `README.md` file directly. Use the yaml format and the properties documented in the [project properties](#project-properties) section below to add a new project, for example:
    ```yaml
    - name: Tensorflow
      github_id: tensorflow/tensorflow
      pypi_id: tensorflow
      conda_id: tensorflow
      labels: ["tensorflow"]
      category: ml-frameworks
    ```
- Please create an individual issue or pull request for each project.
- Please use the following title format for the issue or pull request: `Add project: project-name`.
- If a project doesn't fit into any of the pre-existing categories, it should go under the `Others` category by not assigning any category. You can also suggest a new category via the add or update category template on the [issue page](https://github.com/mkdocs-ng/catalog/issues/new/choose).

### Automatic discovery

Every week, before the list is regenerated, `.github/scripts/discover.py` adds new plugins and themes from PyPI to the end of `projects.yaml`. It looks at packages whose name contains "mkdocs" or that depend on MkDocs, and whose latest wheel declares a `mkdocs.plugins` or `mkdocs.themes` entry point. The same rule applies wherever the code lives:

- **With a public repository or source page** (GitHub, GitLab, Codeberg, a self-hosted GitLab or Forgejo): added when it had a release in the last two years, or when it still gets at least 1,000 PyPI downloads a month however old it is. The website shows how long ago its code last changed.
- **Without any source link on PyPI**: added when it had a release in the last two years and at least 500 downloads a month, so empty placeholder packages stay out.

Projects off GitHub are ranked with the same score as the rest. Their stars, last commit and avatar come from their own forge, and their license and releases from PyPI. The category is guessed from the package summary, so feel free to move a project to a better one.

To keep a package out for good (for example when its author asks), add its PyPI name to [`discovery/ignore.yaml`](discovery/ignore.yaml) and remove it from `projects.yaml`. To see what would be added without changing anything:

```bash
pip install pyyaml
python .github/scripts/discover.py
```

## Update a project

If you like to suggest or contribute a project update, choose one of the following ways:

- Suggest a project update by opening an issue: Please use the update project template from the [issue page](https://github.com/mkdocs-ng/catalog/issues/new/choose) and fill in the requested information.
- Update a project by modifying the [projects.yaml](https://github.com/mkdocs-ng/catalog/blob/main/projects.yaml) and submitting a pull request with your changes. This can also be done directly via the [Github UI](https://github.com/mkdocs-ng/catalog/edit/main/projects.yaml).

Before opening an issue or pull request, please ensure that you adhere to the following guidelines:

- Only update the project in the `projects.yaml` and never to the `README.md` file directly. Use the yaml format and the properties documented in the [project properties](#project-properties) section below to update a new project.
- Please create an individual issue or pull request for each project.
- Please use the following title format for the issue or pull request: `Update project: project-name`.

## Project properties

| Property | Description |
| --- | --- |
| `name` | **Required.** Name of the project, unique in the catalog. |
| `category` | One of the category IDs at the top of `projects.yaml`. Without it the project is listed under Others. |
| `github_id` | The GitHub repository, e.g. `mkdocs-ng/mkdocs-sumi`. Stars, activity, releases and contributors come from it. |
| `gitlab_id` | The GitLab.com repository, for projects that aren't on GitHub. For a self-hosted GitLab, Codeberg or another Forgejo, set `homepage` to the repository's page instead; its data is read from there. |
| `pypi_id` | The package on [PyPI](https://pypi.org). Monthly downloads come from it. |
| `labels` | `plugin`, `theme`, `markdown` or `project`. The `ng-tested` label marks projects that pass the MkDocs NG [plugin compatibility test](https://github.com/mkdocs-ng/mkdocs/blob/main/compat/cases.yaml); the weekly update sets it, so don't add it by hand. |
| `mkdocs_plugin`, `mkdocs_theme`, `markdown_extension` | The names to put in `mkdocs.yml`. The website shows them in the setup snippet, and the usage scan looks for them. |
| `description` | A one-line description. Without it, the repository's description is used. |
| `homepage`, `license` | Only when the repository's are wrong or missing. |
| `extra_dependencies` | Extras a feature needs, e.g. `{plugins.social: mkdocs-material[imaging]}`. |
| `shadowed` | `[mkdocs_plugin]` or `[mkdocs_theme]` when an earlier project already uses the same name. |
| `maintainers`, `notes` | Set by the [claim](https://github.com/mkdocs-ng/catalog/issues/new?template=06_claim-project.yml) process. |

## Improve the data and the website

Every week [.github/scripts/collect.py](.github/scripts/collect.py) collects the data for each project in `projects.yaml` into `history/`. The website pages come from [website/generate.py](website/generate.py) and [website/storefront.py](website/storefront.py), the README from [website/readme.py](website/readme.py) and the weekly release notes from [website/digest.py](website/digest.py). Issues and pull requests for any of them are welcome here.

## Code of Conduct

All members of the project community must abide by the [Contributor Covenant, version 2.0](./.github/CODE_OF_CONDUCT.md). Only by respecting each other we can develop a productive, collaborative community. Instances of abusive, harassing, or otherwise unacceptable behavior may be reported by contacting a project maintainer.
