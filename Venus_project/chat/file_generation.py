"""Waiting line in front of the answer model (15/12/2026).

The local model answers one question at a time (llama-server -np 1).  Questions
wait here in order of arrival, so that the page can say how many questions are
before it instead of an unexplained wait.  A question whose page was closed
leaves the line without blocking the others.  One line per process (waitress
serves Venus with threads in one process).
"""
import threading

from django.conf import settings


class FileGenerations:
    def __init__(self, capacite=1):
        self.capacite = max(int(capacite), 1)
        self._condition = threading.Condition()
        self._prochain_ticket = 0
        self._premier_en_attente = 0  # smallest ticket not started nor left
        self._en_cours = set()
        self._partis = set()  # tickets that left before their turn

    def entrer(self):
        with self._condition:
            ticket = self._prochain_ticket
            self._prochain_ticket += 1
            return ticket

    def _avancer(self):
        while self._premier_en_attente in self._partis:
            self._partis.discard(self._premier_en_attente)
            self._premier_en_attente += 1

    def position(self, ticket):
        """Questions before this one: those being answered and those waiting ahead."""
        with self._condition:
            if ticket in self._en_cours:
                return 0
            devant = sum(1 for t in range(self._premier_en_attente, ticket) if t not in self._partis)
            return devant + len(self._en_cours)

    def _peut_demarrer(self, ticket):
        return ticket == self._premier_en_attente and len(self._en_cours) < self.capacite

    def essayer_demarrer(self, ticket, attente):
        """Start when it is this ticket's turn; False if still waiting after `attente` s."""
        with self._condition:
            if not self._peut_demarrer(ticket):
                self._condition.wait_for(lambda: self._peut_demarrer(ticket), timeout=attente)
            if not self._peut_demarrer(ticket):
                return False
            self._en_cours.add(ticket)
            self._premier_en_attente += 1
            self._avancer()
            self._condition.notify_all()
            return True

    def sortir(self, ticket):
        """End of the answer, or the page left before its turn."""
        with self._condition:
            if ticket in self._en_cours:
                self._en_cours.discard(ticket)
            elif ticket >= self._premier_en_attente:
                self._partis.add(ticket)
                self._avancer()
            self._condition.notify_all()


FILE_GENERATIONS = FileGenerations(getattr(settings, 'M2_GENERATIONS_SIMULTANEES', 1))
