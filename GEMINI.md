# GEMINI.md

# Personal Work & Knowledge Management System

## Project Background

This is an existing personal work and knowledge management system that has undergone multiple development iterations.

The project is currently in the system remediation and integration phase.

The primary objective is to improve existing functionality, complete business workflows, integrate isolated modules, establish data consistency, and improve overall maintainability.

## Product Vision

The system should provide a unified personal workflow:

Capture → Organize → Execute → Review → Knowledge Accumulation → Search.

## Core Business Modules

- Dashboard
- Inbox
- Notes
- Tasks
- Projects
- Problems
- Reports
- Knowledge
- Search
- Settings

These are target business areas. Inspect the actual project before assuming every module exists.

## Technology Baseline

- Python / Conda
- FastAPI
- SQLite
- Markdown file storage
- HTML / CSS / Native JavaScript
- Docker Compose
- rclone
- WebDAV

## Data Principles

Markdown files are the authoritative source for content.

SQLite stores metadata, relationships, and rebuildable indexes.

The worklog directory is the primary source of work records and attachments.

The data directory stores application metadata and SQLite data.

The synchronization container must not modify source worklog files.

## Current Problems

- Incomplete features.
- UI-only implementations.
- Incomplete business workflows.
- Isolated modules and plugins.
- Inconsistent data models.
- Frontend/backend contract mismatches.
- Incomplete user interactions.
- Architectural inconsistencies.
- Regression issues.

## Development Priorities

1. Preserve existing data and working functionality.
2. Audit the actual implementation.
3. Establish a verified architecture baseline.
4. Complete core business workflows.
5. Integrate related modules.
6. Improve frontend consistency.
7. Establish automated testing and regression protection.

## Important Instruction

Never assume the existing implementation matches this document.

Always inspect the real codebase and update architecture documentation based on verified evidence.
