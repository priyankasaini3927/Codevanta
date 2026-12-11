
import { BrowserRouter, Routes, Route } from "react-router-dom";

import Landing from "./pages/Landing";
import Dashboard from "./pages/Dashboard";
import Login from "./pages/Login";
import Signup from "./pages/Signup";
import Repositories from "./pages/Repositories";
import Issues from "./pages/Issues";
import AIReview from "./pages/AIReview";
import PullRequests from "./pages/PullRequests";
import Reports from "./pages/Reports";
import Settings from "./pages/Settings";

import GlassTransition from "./components/GlassTransition";

function App() {
  return (
    <BrowserRouter>
      <GlassTransition />

      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/login" element={<Login />} />
        <Route path="/signup" element={<Signup />} />
        <Route path="/dashboard" element={<Dashboard />} />

        <Route path="/repositories" element={<Repositories />} />
        <Route path="/issues" element={<Issues />} />
        <Route path="/code-review" element={<AIReview />} />
        <Route path="/pull-requests" element={<PullRequests />} />
        <Route path="/reports" element={<Reports />} />
        <Route path="/settings" element={<Settings />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;
