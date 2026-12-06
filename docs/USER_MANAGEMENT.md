# User Management System

## Overview

The User Management system (Epic wq5) adds multi-user support to vtt-transcribe with secure authentication, encrypted API key storage, and job history tracking.

## Features

### Authentication & Authorization
- **User Registration**: Create accounts with an email and a password. The email is the only login name: there is no
  separate username. Emails are trimmed and lower-cased when stored and compared, so `Alice@Example.com` and
  `alice@example.com` are the same account.
- **JWT-based Authentication**: OAuth2 password flow with secure token-based access
- **Password Security**: Bcrypt hashing for password storage
- **Role-based Access**: Support for regular users and superusers

### API Key Management
- **Encrypted Storage**: API keys encrypted using Fernet (symmetric encryption)
- **Multi-Service Support**: Store keys for OpenAI, HuggingFace, and other services
- **Key Metadata**: Track key names, creation dates, and last usage
- **Per-User Keys**: Each user manages their own API keys

### Job History
- **Transcript Storage**: All transcription results saved to database
- **Job Tracking**: Monitor status (pending, processing, completed, failed)
- **Detailed Metadata**: Language detection, translation, diarization flags
- **User Statistics**: Summary of job counts and success rates

## Database Schema

### Users Table
```sql
- id: Primary key
- email: Unique email address, stored trimmed and lower-cased; the login name
- username: Retired (before 0.4 it was the login name). Kept because existing databases have it NOT NULL UNIQUE:
  old accounts keep their value, new ones get a random placeholder. Never shown or looked up.
- hashed_password: Bcrypt-hashed password
- is_active: Account status flag
- is_superuser: Admin privileges flag
- approval: "pending" (a sign-up waiting for an administrator) or "approved"; databases from before approvals get the
  column with every existing account approved
- created_at: Account creation timestamp
- updated_at: Last modification timestamp
```

### Blocked Registrations Table
```sql
- id: Primary key
- email: Blocked email, trimmed and lower-cased
- oauth_provider, oauth_subject: Blocked OAuth identity (null for a password account)
- created_at: When the administrator blocked it
```

### API Keys Table
```sql
- id: Primary key
- user_id: Foreign key to users
- service: Service name (openai, huggingface, etc.)
- encrypted_key: Fernet-encrypted API key
- key_name: User-friendly key identifier
- created_at: Key creation timestamp
- last_used_at: Last usage timestamp
```

### Transcription Jobs Table
```sql
- id: Primary key
- job_id: UUID for job identification
- user_id: Foreign key to users
- filename: Original file name
- status: Job status (pending, processing, completed, failed)
- transcript: Transcribed text content
- error: Error message if failed
- detected_language: Language detected by Whisper
- translated_to: Target language if translated
- with_diarization: Whether diarization was applied
- created_at: Job start timestamp
- completed_at: Job completion timestamp
```

## API Endpoints

### Authentication
- `POST /auth/register` - Create an account. With email configured (`SMTP_HOST`): `{"email"}` only (a password, if sent, is
  ignored and never stored); answers `202 {"detail": ...}` with the same text whether the address is new, waiting for its link
  or already confirmed, and emails a confirmation link to new and waiting addresses. The person chooses the password when
  they use the link (`POST /auth/verify-email` with `{"token", "password"}`). Without email: `{"email", "password"}`; `400 Email
  is already registered` when the email exists in any letter case; answers `201
  {id, email, is_active, is_superuser, must_change_password, approval}`, a new account's `approval` is `"pending"`. Either way
  `403 This email cannot register here.` when an administrator blocked it.
- `POST /auth/token` - Sign in (OAuth2 password form). The form's `username` field carries the **email**, in any letter
  case; a wrong email or password is `401 Incorrect email or password`. The token's `sub` is the account id.
- `GET /auth/me` - The signed-in account, the same fields as registration (no username). It answers for a pending account
  too, so the web app can show its waiting screen.
- `GET /oauth/callback/{provider}` - Redirects to the web app with `#token=…&email=…`, or `#error=…`. A new account is
  created only from an email the provider verified (Google, GitHub); otherwise `#error=email_unverified`. New accounts
  start pending, like password sign-ups; a blocked email or subject gets `#error=registration_blocked`.

### API Key Management
- `POST /api-keys/` - Create encrypted API key
- `GET /api-keys/` - List user's API keys
- `GET /api-keys/{key_id}` - Get specific API key details
- `DELETE /api-keys/{key_id}` - Delete API key

### Job History
- `GET /job-history/` - List user's transcription jobs (with filtering)
- `GET /job-history/{job_id}` - Get detailed job information
- `DELETE /job-history/{job_id}` - Delete job from history
- `GET /job-history/stats/summary` - Get user statistics

## Setup

### Environment Variables

Add to your `.env` file:

```bash
# Database (choose one)
DATABASE_URL=sqlite+aiosqlite:///./vtt_transcribe.db  # Development
# DATABASE_URL=postgresql+asyncpg://user:pass@localhost/vtt_transcribe  # Production

# Generate secrets using the built-in tool (requires cryptography package):
# First, install deps: uv sync
# Then run: uv run python scripts/generate_secrets.py
# Copy the output below:
SECRET_KEY=your-secret-key-here
ENCRYPTION_KEY=your-encryption-key-here

# JWT Configuration
JWT_ALGORITHM=HS512
ACCESS_TOKEN_EXPIRE_MINUTES=30
```

### Install Dependencies

```bash
# Install with API and database support
uv sync

# Or update existing environment
uv pip install sqlalchemy[asyncio] asyncpg aiosqlite python-jose[cryptography] bcrypt cryptography
```

### Database Initialization

**Option 1: Automatic (via API startup)**
```bash
# Database tables are created automatically when the API starts
uv run uvicorn vtt_server.app:app
```

**Option 2: Manual (using script)**
```bash
uv run python scripts/init_db.py
```

## Usage Examples

### User Registration
```bash
# Without SMTP (the password is set here); with SMTP send only the email: the emailed link sets the password
curl -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{
    "email": "user@example.com",
    "password": "secure_password"
  }'
```

### Login
```bash
curl -X POST http://localhost:8000/auth/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  --data-urlencode "username=user@example.com" --data-urlencode "password=secure_password"

# The OAuth2 form names the field "username"; it carries the email

# Response: {"access_token": "eyJ...", "token_type": "bearer"}
```

### Create API Key
```bash
curl -X POST http://localhost:8000/api-keys/ \
  -H "Authorization: Bearer eyJ..." \
  -H "Content-Type: application/json" \
  -d '{
    "service": "openai",
    "api_key": "sk-...",
    "key_name": "My OpenAI Key"
  }'
```

### List Jobs
```bash
# All jobs
curl http://localhost:8000/job-history/ \
  -H "Authorization: Bearer eyJ..."

# Filter by status
curl http://localhost:8000/job-history/?status_filter=completed \
  -H "Authorization: Bearer eyJ..."
```

### Get Job Statistics
```bash
curl http://localhost:8000/job-history/stats/summary \
  -H "Authorization: Bearer eyJ..."
```

## Security Considerations

### Password Security
- Passwords are hashed using bcrypt with automatic salt generation
- Plaintext passwords are never stored in the database
- Password verification uses constant-time comparison

### API Key Encryption
- API keys are encrypted using Fernet (AES-128-CBC)
- Encryption key must be kept secure and backed up
- Changing ENCRYPTION_KEY will invalidate existing keys

### JWT Tokens
- Tokens expire after configured duration (default 30 minutes)
- SECRET_KEY must be kept secure and unique per deployment
- Tokens are stateless (no server-side session storage)

### Best Practices
1. Use strong, unique SECRET_KEY and ENCRYPTION_KEY
2. Never commit `.env` files to version control
3. Use PostgreSQL for production (better concurrency than SQLite)
4. Enable HTTPS in production
5. Implement rate limiting for authentication endpoints
6. Regularly rotate API keys
7. Monitor failed login attempts

## Database Migrations

On start-up the server adds any columns a newer version introduced and stores every email trimmed and lower-cased (0.4
made the email the login name). Every account keeps its id, jobs and keys. If two accounts' emails differ only in letter
case or spaces, the server **refuses to start** and names them (for example `alice@example.com: accounts 2, 5`), and
changes nothing: merging would hand one person's jobs to another. Change or delete all but one of each by hand (for
example `UPDATE users SET email = 'alice+old@example.com' WHERE id = 5`), then start again.

For larger schema changes, consider using Alembic:

```bash
# Install Alembic
uv pip install alembic

# Initialize Alembic
alembic init alembic

# Create migration
alembic revision --autogenerate -m "Add user management tables"

# Apply migration
alembic upgrade head
```

## Testing

Tests for the user management API are located in `tests/test_api/`, including:
- `test_auth.py` - Authentication endpoints

Run tests:
```bash
make test
```

## Architecture Notes

### Async Database Operations
- Uses SQLAlchemy 2.0+ with async support
- AsyncSession for all database operations
- Connection pooling configured for production use

### Dependency Injection
- FastAPI dependencies for authentication
- Database session lifecycle management
- Automatic cleanup of resources

### Error Handling
- HTTP 401 for authentication failures
- HTTP 403 for authorization failures
- HTTP 404 for missing resources
- Detailed error messages in development mode

## Future Enhancements

Potential improvements:
- Password reset flow (email-based)
- Two-factor authentication (TOTP)
- API rate limiting per user
- User quotas and billing
- Team/organization support
- SSO integration (OAuth2 providers)
- Audit logging
- Key rotation automation


## Administration

Administrators (`is_superuser`) get an **Admin** page in the UI and these endpoints (all require an admin bearer token):

| Endpoint | What it does |
|---|---|
| `GET /admin/requests` | pending registration requests, oldest first: `{count, requests: [{id, email, provider, email_verified, requested_at}]}` (`provider` is `password` or the OAuth provider) |
| `POST /admin/requests/{id}/approve` | approve a pending account and email the user |
| `POST /admin/requests/{id}/reject` | delete a pending account and email a short notice (`204`) |
| `POST /admin/requests/{id}/block` | as reject, and refuse that email and OAuth subject from now on (`204`) |
| `GET /admin/users?q=&limit=&offset=` | list users (never includes password hashes), with job counts |
| `GET /admin/users/{id}` | one user |
| `POST /admin/users/{id}/deactivate` / `activate` | block or re-enable sign-in and API use (data is kept) |
| `POST /admin/users/{id}/reset-password` | set a temporary password (generated unless `temporary_password` is given), returned once; the user must change it at next sign-in |
| `POST /admin/users/{id}/make-admin` / `remove-admin` | grant or revoke admin rights (granting also approves a pending account) |
| `DELETE /admin/users/{id}` | permanently delete the user, their API keys, jobs and stored job files |

Guards: you cannot deactivate, delete or demote yourself, and the last active administrator cannot be deactivated, deleted or demoted.

### Tiers on the Admin page

The **Tiers** section under the user list shows every tier with its storage allowance, retention, upload buffer and how many
users are on it (`GET /admin/tiers`). The form takes the units an administrator thinks in and converts them for the API,
which keeps bytes:

| Field | Unit | Blank | Other values |
|---|---|---|---|
| Storage | GB (fractions allowed) | follow the platform | `0` means no limit |
| Retention | platform default, a number of days, keep until deleted, or delete after download | follow the platform | days must be a whole number, 1 or more |
| Buffer | MB (fractions allowed) | follow the platform | |

- **New tier** creates one (`POST /admin/tiers`); the name takes letters, digits, spaces, `-` and `_`, up to 50 characters.
- **Edit** changes the settings of a tier (`PATCH /admin/tiers/{name}`); the name never changes. Clearing a field returns that
  setting to the platform's.
- **Delete** removes a tier after a confirmation (`DELETE /admin/tiers/{name}`). The API refuses a tier that users are on
  (`409`, "Users are on this tier: move them first"); the page shows that message and keeps the tier. The default tier
  (`basic`) has no Delete button.
- Input is checked in the page before anything is sent; whatever the API still refuses is shown as it words it.

In the user list, the Tier column is a picker of these tiers; choosing one calls `PUT /admin/users/{id}/tier`.

### Registration requests

New sign-ups are pending until approved. A pending account can sign in and read `GET /auth/me`, but every other signed-in
endpoint and the WebSocket answer `403 Your account is waiting for an administrator's approval.` The request routes above
answer `404` for an account that is not pending, so each request is decided once. Each new request emails every active
administrator (when `SMTP_HOST` is set). A rejected person may sign up again; a blocked one may not, by password or by any
provider.

### Other guards

A user flagged for a reset can sign in but every endpoint except `GET /auth/me` and `POST /auth/change-password` answers
`403 Password change required` until they change it. Deactivated users get `403` at sign-in and `400` on existing tokens.
Accounts that sign in through OAuth have no password to reset.

### Making the first administrator

Register normally (the account starts pending), then promote it on the server, which also approves it:

```bash
docker compose exec <service> python -m vtt_server.manage promote you@example.com
python -m vtt_server.manage list
```
