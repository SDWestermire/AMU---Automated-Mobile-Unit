# fsm.py
# Version: 6.0.0
# Date: 27 May 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot
#
# Purpose:

class FSMContext:
    """
    Runtime context presented to FSM states.

    Holds semantic inputs only:
    - belief
    - safety status
    - monotonic time
    """

    def __init__(self, belief, safety_ok=True, t=0.0):
        self.belief = belief
        self.safety_ok = safety_ok
        self.t = t



class FSMState:
    """
    Base class for semantic intent states.
    States do NOT own transitions; the FSM engine does.
    """

    @property
    def intent(self) -> str:
        # Used for observability only (StateSnapshot / IntentEvent)
        return self.__class__.__name__.replace("State", "")

    def on_enter(self, context):
        pass

    def on_exit(self, context):
        pass

    def should_exit(self, context) -> bool:
        return False

    def select_next_state(self, context):
        return None


class PostState(FSMState):
    """
    FEBA / Position of Readiness.

    - Logical start and end of patrol
    - Only state allowed to release Patrol
    - Validates authorization, readiness, and location
    """

    def should_exit(self, context) -> bool:
        # Stay in Post unless ALL conditions are satisfied
        belief = context.belief

        return (
            context.safety_ok
            and getattr(belief, "mission_capable", False)
            and getattr(belief, "within_operating_zone", False)
            and getattr(belief, "authorized_for_patrol", False)
        )

    def select_next_state(self, context):
        # FEBA crossed — release the Devil Dogs
        if getattr(context.belief, "authorized_for_patrol", False):
            return PatrolState()

        return None


class PatrolState(FSMState):
    """
    Nominal working intent.
    Movement semantics live in the Controller, not here.
    """

    def on_enter(self, context):
        # Optional: configure SMM nominal motion here
        pass

    def should_exit(self, context) -> bool:
        # Persistent until another state supersedes it
        return False

    def on_exit(self, context):
        pass


class ObjectiveFSM:
    """
    Owns the active objective (intent) and transitions.
    """

    def __init__(self, cfg: dict | None = None):
        """
        cfg is accepted for future extensibility but
        FSM owns its own initial intent.
        """
        self.cfg = cfg or {}

        # FEBA doctrine: all missions start at Post
        self._state: FSMState = PostState()
        self._state.on_enter(None)

    @property
    def current_state(self) -> FSMState:
        return self._state

    def step(self, context) -> FSMState:
        if not self._state.should_exit(context):
            return self._state

        next_state = self._state.select_next_state(context)
        if next_state is None:
            return self._state

        self._state.on_exit(context)
        self._state = next_state
        self._state.on_enter(context)

        return self._state
        

    def current_objective(self) -> str:
        """
        Return the semantic intent of the current FSM state.
        Used by SMM and observability.
        """
        return self._state.intent

    def should_complete_current(self, belief, observed) -> bool:
        """
        Return True if the current objective has completed
        and should be re-evaluated.

        For now:
        - Objectives are persistent
        - Completion is always False
        """
        return False

    def current_state_name(self) -> str:
        """
        Return the human-readable name of the current FSM state.
        Used for observability and logging.
        """
        return self._state.intent
