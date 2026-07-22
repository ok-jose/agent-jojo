import { MessageSquare, Bot, Activity, Database, BarChart3, FileText } from "lucide-react";
import { Link, useLocation } from "react-router-dom";

const navItems = [
  { id: "/", label: "对话", icon: MessageSquare },
  { id: "/agent-testbed", label: "Agent 测试台", icon: Bot },
  { id: "/trace", label: "Trace 看板", icon: Activity },
  { id: "/vectors", label: "向量库", icon: Database },
  { id: "/evaluator", label: "Evaluator", icon: BarChart3 },
];

export function Navigation() {
  const location = useLocation();

  return (
    <nav className="fixed left-0 top-0 h-screen w-56 bg-gray-900 text-white flex flex-col border-r border-gray-800">
      <div className="p-4 border-b border-gray-800">
        <div className="flex items-center gap-2">
          <FileText className="w-6 h-6 text-blue-400" />
          <span className="font-bold text-lg">Agent Jojo</span>
        </div>
      </div>

      <div className="flex-1 py-4 overflow-y-auto">
        {navItems.map((item) => {
          const Icon = item.icon;
          const isActive = location.pathname === item.id;

          return (
            <Link
              key={item.id}
              to={item.id}
              className={`flex items-center gap-3 px-4 py-3 mx-2 rounded-lg transition-all duration-200 ${
                isActive
                  ? "bg-blue-600 text-white"
                  : "text-gray-400 hover:bg-gray-800 hover:text-white"
              }`}
            >
              <Icon className="w-5 h-5" />
              <span className="text-sm font-medium">{item.label}</span>
            </Link>
          );
        })}
      </div>

      <div className="p-4 border-t border-gray-800">
        <div className="text-xs text-gray-500 text-center">
          Powered by CopilotKit
        </div>
      </div>
    </nav>
  );
}
