"""Role checks of the shop app."""


def check_role(user, role):
    """Whether the user has the role."""
    return role in user.roles
